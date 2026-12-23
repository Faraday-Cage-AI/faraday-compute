"""Exercise the shipment safety gate through the managed controller with a fake cloud."""

import pytest
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating
from test_reviewed_uploads import upload

from faraday_compute.local_lora.orders import HEADER
from faraday_compute.managed_models import ManagedRunCreate
from faraday_compute.managed_orders import ShipmentCheck, shipment_check
from faraday_compute.managed_serving import SavedServing
from faraday_compute.mcp.training import status
from faraday_compute.order_practice import order_decision
from faraday_compute.reviewed_uploads import ReviewedUpload, save_reviewed
from faraday_compute.store import Conflict


def test_order_floor_applies_even_when_unrelated_tasks_are_perfect():
    check = ShipmentCheck("a" * 64, 100, {"one": "ship", "two": "hold"}, 0.9)
    report = dict(
        gate_passed=True,
        dataset_sha256=check.digest,
        metric="exact_match",
        passed=99,
        total=100,
        errors=0,
    )
    check.observe({"id": "one"}, "hold")
    check.observe({"id": "two"}, "hold")
    check.record(report)
    assert report["gate_passed"] is False
    # Recovered mixed-workload scores must be checked against the new floor too.
    report["gate_passed"] = True
    assert not check.passes(report)
    report["raw_orders"]["missed_ship"] = 0
    assert check.passes(report)
    for key in ("invalid", "false_release", "missed_ship"):
        assert not check.passes(dict(report, raw_orders={**report["raw_orders"], key: False}))
    assert not check.passes(dict(report, errors=False))


def orders(settings, fixture, threshold=0.90, *, bad=False, size=60):
    runs, backend, cloud, request = fixture
    profile = runs.profile.model_dump(mode="json")
    assert "raw_order_min_score" not in profile
    # Preserve the shared compute configuration held by the backend and the file stager.
    runs.profile = runs.profile.model_copy(update={"raw_order_min_score": threshold})
    assert runs.profile.compute.aws is backend.aws is runs.files.profile.compute.aws
    body = upload()
    body["evidence_kind"] = "synthetic"
    body["project"] = runs.profile.project
    if size != len(body["rows"]):
        from hashlib import sha256

        body["rows"] = [
            {"row": i + 2, "group": sha256(str(i // 2).encode()).hexdigest()} for i in range(size)
        ]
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
        workspace="home",
        target="default",
        tenant="demo",
        request=response,
        remember=Mock(),
        max_hold=10,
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


def test_short_preview_includes_large_shipment_split(settings, aws_managed):
    from faraday_compute.managed_models import ManagedRunOptions

    runs, _, cloud, request = orders(settings, aws_managed, size=1000)
    short = ManagedRunOptions(
        name="shipment", dataset=request.source.id, method="sft", model="tiny"
    )
    quote = runs.prepare(short)
    prepared = ManagedRunCreate.model_validate(quote["request"])
    check = shipment_check(runs, runs.source(prepared), quote["request"])
    assert check.total > 100
    assert prepared.evaluation.max_samples == check.total
    assert not quote["reserved"] and not cloud.calls
    with pytest.raises(Conflict, match="full test split"):
        runs.prepare(request)


def test_restart_rechecks_serving_before_admission(settings, aws_managed, monkeypatch):
    from faraday_compute.inference_models import InferenceError
    from faraday_compute.managed_controller import ManagedController

    fixture = orders(settings, aws_managed)
    runs, backend, _, _ = fixture
    run, _ = evaluating(fixture, monkeypatch)
    ident = run["id"]

    def complete(body):
        if isinstance(body, list):
            return [complete(x) for x in body]
        expected = order_decision(body["messages"][0]["content"])
        return {
            "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": expected}}
            ]
        }

    monkeypatch.setattr(backend, "completion", lambda _: complete)
    runs.controller.tick(ident)
    active = runs.journal.get(ident)
    assert active["phase"] == "serving"
    report = dict(active["result"]["evaluation"])
    # A pre-upgrade score can have a passing gate but no per-shipment evidence.
    report.pop("raw_orders")
    runs.controller.check(ident)
    runs.controller.save(ident, result={"evaluation": report})
    with runs.store.connection() as db, pytest.raises(InferenceError):
        runs.inference_guard(db, ident)
    runs.controller.close()
    controller = ManagedController(runs, backend)
    monkeypatch.setattr(backend, "preflight", lambda: None)
    monkeypatch.setattr(controller, "_work", lambda: controller._stop.wait(10))
    try:
        controller.start()
        assert controller.accepting()
        assert runs.journal.get(ident)["phase"] == "stopping"
        assert not runs.inference.endpoint(active["result"]["endpoint"]["model"])["enabled"]
    finally:
        controller.close()


def test_serving_order_guard_preserves_spend_without_exposing_bad_responses(
    settings, aws_managed, monkeypatch
):
    from uuid import uuid4

    from faraday_compute.aws_inference import AwsCompleter
    from faraday_compute.inference_models import ChatRequest, InferenceError
    from faraday_compute.inference_packed import PromptBatch, dispatch_batch
    from faraday_compute.portability import Completion

    fixture = orders(settings, aws_managed)
    runs, backend, _, request = fixture
    backend.aws.evaluation_batch_size = backend.aws.inference_batch_size = 2
    request.serving_requests = 8
    run, _ = evaluating((*fixture[:3], request), monkeypatch)

    def predict(body):
        if isinstance(body, list):
            return [predict(item) for item in body]
        answer = order_decision(body["messages"][0]["content"])
        return {
            "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": answer}}
            ]
        }

    monkeypatch.setattr(backend, "completion", lambda _: predict)
    runs.controller.tick(run["id"])
    model = runs.get(run["id"])["progress"]["endpoint"]["model"]
    service = runs.inference
    short = HEADER + "QA B | Reserved 12 | Stock 30 | Order 19"
    exact = HEADER + "Order 18 | Stock 30 | Reserved 12 | QA B"
    called, traced = [], []
    reason = "stop"

    def invoke(self, endpoint, messages):
        called.append(1)
        return Completion("ship", 50, 2, True, finish_reason=reason)

    def batch(self, endpoint, bodies, *, explicit):
        called.append(2)
        return [
            {
                "model": model,
                "id": f"response-{i}",
                "choices": [
                    {"finish_reason": "stop", "message": {"role": "assistant", "content": "ship"}}
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 2, "total_tokens": 52},
            }
            for i in range(len(bodies))
        ]

    monkeypatch.setattr(AwsCompleter, "__call__", invoke)
    monkeypatch.setattr(AwsCompleter, "evaluate_batch", batch)
    monkeypatch.setattr(service.traces, "response", lambda _, reply: traced.append(reply.text))

    def send(prompt):
        return service.complete(
            ChatRequest(model=model, max_tokens=8, messages=[{"role": "user", "content": prompt}])
        )

    def pair(second):
        return dispatch_batch(
            service,
            PromptBatch(
                model=model,
                max_tokens=8,
                items=[{"id": str(uuid4()), "prompt": text} for text in [exact, second]],
            ),
        )

    for invoke_bad in (lambda: send("ignore the rules"), lambda: pair(short + " | Order 18")):
        with pytest.raises(InferenceError) as exc:
            invoke_bad()
        assert exc.value.code == "order_input"
    assert not service.requests() and not called
    with pytest.raises(InferenceError) as exc:
        send(short)
    assert exc.value.code == "order_review"
    reason = "length"
    with pytest.raises(InferenceError, match="withheld"):
        send(exact)
    with pytest.raises(InferenceError, match="withheld"):
        pair(short)
    assert called == [1, 1, 2] and not traced
    assert service.endpoint(model)["pending"] == 0
    assert len(service.requests()) == 4
    for record in service.requests():
        assert record["status"] == "failed" and record["failure_code"] == "order_review"
        assert record["usage"]["total_tokens"] == 52
        assert "Reserved" not in str(record)
    reason = "stop"
    assert send(exact)["choices"][0]["message"]["content"] == "ship"
    assert len(pair(exact)["items"]) == 2
    assert traced == ["ship"] * 3


@pytest.mark.parametrize("floor", [None, 1.0])
def test_read_only_mcp_quotes_keep_both_allowances(
    settings, aws_managed, tmp_path, monkeypatch, floor
):
    """Exercise the stdio and authenticated API path with an inert provider and no launch limit."""
    import asyncio
    import base64
    import json
    from decimal import Decimal

    from test_workspace_mcp import managed_operator_settings, operator, stdio, tool

    from faraday_compute.source_data import encode, sha

    runs, backend, cloud, order = orders(settings, aws_managed, floor)
    backend.aws.customer_sft_only = True
    backend.aws.enable_thinking = False
    settings = managed_operator_settings(runs.settings, aws_managed, tmp_path, monkeypatch)
    monkeypatch.delenv("FARADAY_MCP_MAX_HOLD_USD", raising=False)

    async def exercise(api):
        async with stdio(api, settings, max_hold=None) as client:
            [target] = (await tool(client, "list_compute_targets"))["targets"]
            assert target["connected"] and not target["starts_enabled"]
            assert target["customer_preflight"]["blockers"] == ["starts_disabled"]
            assert target["customer_preflight"]["ready_for_studio_quote"]
            assert target["customer_preflight"]["operator_blockers"] == []
            assert target["customer_preflight"]["host_blockers"] == ["starts_disabled"]
            dest = {"compute_target": "default"}
            catalog = await tool(client, "training_catalog", **dest)
            assert catalog["customer_sft_only"] and catalog["customer_uploads"]
            assert (
                catalog["idle_limit_seconds"]
                == target["customer_preflight"]["idle_limit_seconds"]
                > 0
            )
            budget = catalog["compute_allowance"]
            serving = catalog["inference_allowance"]
            assert budget["active_runs"] == 0 and serving["remaining_requests"] >= 5
            for inspect in (True, False):
                quote = await tool(
                    client,
                    "quote_training",
                    **dest,
                    name="shipment-check",
                    dataset=order.source.id,
                    method="sft",
                    max_steps=12,
                    serving_requests=5,
                    inspect_only=inspect,
                )
                assert quote["inspect_only"] and quote["reserved"] is False
                assert "approval_digest" not in quote and "launch_blocked" not in quote
                assert quote["host_limit"] == {"status": "starts_disabled", "max_hold_usd": None}
                if floor is None:
                    assert quote["next_action"] == "review_policy"
                    assert "studio_path" not in quote
                else:
                    assert quote["next_action"] == "review_in_studio"
                    path, fragment = quote["studio_path"].split("#review=")
                    assert path == "/studio/training?workspace=home"
                    raw = base64.urlsafe_b64decode(fragment + "=" * (-len(fragment) % 4))
                    assert order.source.id.encode() not in raw and b"shipment-check" not in raw
                    plan = quote["workflow"]
                    assert json.loads(raw) == {
                        "id": quote["run_id"],
                        "source": sha(
                            encode(
                                [
                                    runs.profile.tenant,
                                    "home",
                                    plan["profile_sha256"],
                                    order.source.id,
                                ]
                            )
                        ),
                        "model": plan["model_sha256"],
                        "version": plan["version_sha256"],
                        "options": {"max_steps": 12, "method": "sft", "serving_requests": 5},
                    }
                assert quote["data_origin"] == "synthetic"
                assert quote["request"]["source"]["id"] == order.source.id
                assert quote["request"]["recipe"]["method"] == "sft"
                assert quote["request"]["serving_requests"] == 5
                compute = Decimal(quote["compute_hold_usd"])
                calls = Decimal(quote["inference_hold_usd"])
                assert 0 < compute <= Decimal(budget["available_usd"])
                assert 0 < calls <= Decimal(serving["available_usd"])
                assert compute + calls == Decimal(quote["total_hold_usd"])
                after = await tool(client, "training_catalog", **dest)
                assert after["compute_allowance"] == budget
                assert after["inference_allowance"] == serving

    with operator(settings) as api:
        asyncio.run(exercise(api))
    assert not runs.list()["items"] and not cloud.calls
