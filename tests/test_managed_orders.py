"""Exercise the shipment safety gate through the managed controller with a fake cloud."""

import pytest
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating
from test_reviewed_uploads import upload

from faraday_compute.local_lora.orders import HEADER
from faraday_compute.managed_models import ManagedProfile, ManagedRunCreate
from faraday_compute.managed_orders import shipment_check
from faraday_compute.managed_serving import SavedServing
from faraday_compute.mcp.training import status
from faraday_compute.order_practice import order_decision
from faraday_compute.reviewed_uploads import ReviewedUpload, save_reviewed
from faraday_compute.store import Conflict


def orders(settings, fixture, threshold=0.90, *, bad=False):
    runs, backend, cloud, request = fixture
    profile = runs.profile.model_dump(mode="json")
    assert "raw_order_min_score" not in profile
    runs.profile = ManagedProfile.model_validate({**profile, "raw_order_min_score": threshold})
    body = upload()
    body["evidence_kind"] = "synthetic"
    body["project"] = runs.profile.project
    for i, row in enumerate(body["rows"]):
        expected = "ship" if i % 2 == 0 else "hold"
        row.update(
            prompt=HEADER + f"Stock {i + 110} | Reserved {10 + i % 2} | Order {i + 100} | QA A",
            answer=("ship" if expected == "hold" else "hold") if bad else expected,
        )
    _, data = save_reviewed(
        ReviewedUpload.model_validate(body), settings, runs.profile, runs.files.sources
    )
    raw = request.model_dump(mode="json")
    raw["source"]["id"] = data["id"]
    return runs, backend, cloud, ManagedRunCreate.model_validate(raw)


def test_threshold_required_before_reservation(settings, aws_managed):
    runs, _, cloud, request = orders(settings, aws_managed, None)
    quote = runs.prepare(request)
    assert not quote["reserved"] and quote["raw_order_review"] == {"min_score": None}
    with pytest.raises(Conflict, match="approved raw order"):
        runs.submit(request, "test")
    assert not runs.list()["items"] and not cloud.calls
    assert "raw_order_min_score" not in runs.profile.model_dump(mode="json")


@pytest.mark.parametrize("change", ["contains", "short", "label"])
def test_unusable_safety_split_rejected_before_start(settings, aws_managed, change):
    runs, _, cloud, request = orders(settings, aws_managed, bad=change == "label")
    if change == "contains":
        request.evaluation.metric = "contains"
    if change == "short":
        request.evaluation.max_samples = 1
    with pytest.raises(Conflict, match="raw order"):
        runs.prepare(request)
    with pytest.raises(Conflict, match="raw order"):
        runs.submit(request, "test")
    assert not runs.list()["items"] and not cloud.calls


@pytest.mark.parametrize("answer", ["ship", "hold", "extra text", "perfect"])
def test_one_false_release_stops_an_otherwise_passing_run(
    settings, aws_managed, monkeypatch, answer
):
    fixture = orders(settings, aws_managed)
    runs, backend, cloud, request = fixture
    assert runs.prepare(request)["raw_order_review"]["min_score"] == 0.90
    run, key = evaluating(fixture, monkeypatch)
    ident = run["id"]
    altered = False

    def complete(body):
        nonlocal altered
        if isinstance(body, list):
            return [complete(x) for x in body]
        expected = order_decision(body["messages"][0]["content"])
        reply = expected
        if not altered and answer != "perfect" and expected != answer:
            reply = answer
            altered = True
        return {
            "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": reply}}
            ]
        }

    monkeypatch.setattr(backend, "completion", lambda _: complete)
    runs.controller.tick(ident)
    item = runs.get(ident)
    report = item["progress"]["evaluation"]
    assert report["score"] >= 0.90 and report["errors"] == 0
    counts = report["raw_orders"]
    assert counts["total"] == counts["checked"] == report["total"]
    assert counts["false_release"] == int(answer == "ship")
    assert counts["missed_ship"] == int(answer == "hold")
    assert counts["invalid"] == int(answer == "extra text")
    assert status(item)["evaluation"]["raw_orders"] == counts
    passes = answer in {"hold", "perfect"}
    assert report["gate_passed"] is passes
    with runs.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM managed_endpoints").fetchone()[0] == int(passes)
    if passes:
        assert item["phase"] == "serving"
        runs.stop(ident, "test")
    else:
        assert item["phase"] == "stopping"
    runs.controller.tick(ident)
    cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(ident)
    session = SavedServing(runs)
    if not passes:
        assert runs.get(ident)["phase"] == "evaluation_failed"
        with pytest.raises(Conflict):
            session.quote(ident, 900, 1)
        return
    assert session.quote(ident, 900, 1)["quote_sha256"]
    current = runs.journal.get(ident)
    check = shipment_check(runs, current["source"], current["request"])
    assert check.passes(report)
    for changed in [None, {}, dict(counts, checked=0), dict(counts, false_release=1)]:
        assert not check.passes(dict(report, raw_orders=changed))
    if answer == "hold":
        runs.profile.raw_order_min_score = 1.0
        with pytest.raises(Conflict, match="raw order safety"):
            session.quote(ident, 900, 1)


@pytest.mark.parametrize("minimum", [None, 0.95])
def test_mcp_does_not_issue_approval_until_policy_is_set(settings, aws_managed, minimum):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock

    from faraday_compute.managed_models import ManagedRunOptions
    from faraday_compute.mcp.operator import Problem
    from faraday_compute.mcp.training import Training, quote_training

    runs, _, cloud, request = orders(settings, aws_managed, minimum)

    async def response(route, body=None, **kwargs):
        if route == "managed-runs/catalog":
            return runs.catalog()
        assert route == "managed-runs/prepare"
        return {
            **runs.prepare(ManagedRunOptions.model_validate(body)),
            "profile_sha256": runs.profile_sha256(),
        }

    op = SimpleNamespace(
        workspace="home", target="default", tenant="demo", request=response, remember=Mock()
    )
    args = Training(dataset=request.source.id, name="shipment", method="sft", model="tiny")
    if minimum is None:
        with pytest.raises(Problem, match="approved raw order"):
            asyncio.run(quote_training(op, args))
        op.remember.assert_not_called()
    else:
        quote = asyncio.run(quote_training(op, args))
        assert quote["raw_order_review"] == {"min_score": minimum}
        op.remember.assert_called_once()
        assert not quote["reserved"]
    assert not runs.list()["items"] and not cloud.calls
