"""Checkpoint comparisons use the provider-free managed controller fixtures."""

import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
from test_managed_sagemaker import (
    aws_managed as aws_managed,
)
from test_managed_sagemaker import (
    evaluating,
    exported,
    review_session,
)
from test_managed_sagemaker import (
    stopped_model as stopped_model,
)
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.checkpoint_comparison import Comparison, compare_models
from faraday_compute.managed_serving import SavedServing
from faraday_compute.store import Conflict


def second(aws_managed, monkeypatch, *, passing=True, name="candidate"):
    runs, backend, cloud, request = aws_managed
    other = request.model_copy(update={"id": uuid4(), "name": name})
    fixture = (runs, backend, cloud, other)
    run, _ = evaluating(fixture, monkeypatch, passing, prepared=exported(fixture, weights=name))
    runs.controller.tick(run["id"])
    cloud.calls.clear()
    return run["id"]


def test_planned_raw_order_floor_survives_missing_scores(settings, aws_managed):
    from test_base_check import failed_endpoint
    from test_managed_orders import orders

    runs, backend, cloud, request = orders(settings, aws_managed, threshold=0.95)

    def failed(minimum):
        evaluation = request.evaluation.model_copy(update={"min_score": minimum})
        run = request.model_copy(update={"evaluation": evaluation, "id": uuid4()})
        return failed_endpoint((runs, backend, cloud, run))[2]

    a, b = failed(0.9), failed(1.0)
    summary = compare_models(runs, a, b)
    assert summary["baseline"]["settings"]["min_score"] == 0.9
    assert summary["baseline"]["raw_order_minimum"] == 0.95
    assert summary["candidate"]["raw_order_minimum"] == 1.0
    assert summary["difference"] is None and "different_settings" in summary["reasons"]
    legacy = compare_models(runs, a, b, include_settings=False)
    assert "raw_order_minimum" not in legacy["baseline"]
    assert not cloud.calls


def test_two_receipts_on_same_tasks(aws_managed, stopped_model, monkeypatch, settings):
    runs, cloud, baseline = stopped_model
    candidate = second(aws_managed, monkeypatch, passing=False)
    before = runs.list()
    result = compare_models(runs, baseline, candidate)
    assert result["reasons"] == []
    assert result["baseline"]["receipt_verified"]
    assert result["candidate"]["gate_passed"] is False
    assert result["difference"]["accuracy_points"] == -100
    assert result["difference"]["estimated_usd_per_correct"] is None
    assert result["candidate"]["scores"]["estimated_usd_per_correct"] is None
    assert result["candidate"]["scores"]["estimated_usd_per_correct_with_startup"] is None
    assert result["difference"]["p50_ms"] is not None
    assert "approved" not in str(result)
    with pytest.raises(Conflict):
        SavedServing(runs).quote(candidate, 900, 1)
    with operator(settings) as api:
        path = f"/v1/trained-models/{baseline}/compare/"
        assert api.get(path + baseline).status_code == 422
        assert api.get(path + uuid4().hex).status_code == 404
        legacy = api.get(path + candidate).json()
        assert "customer_compute" not in legacy["baseline"]
        assert "settings" not in legacy["baseline"] and "settings" not in legacy["candidate"]
        assert "estimated_usd_per_correct_with_startup" not in legacy["candidate"]["scores"]
        assert "estimated_usd_per_correct_with_startup" not in legacy["difference"]
        actual = api.get(
            path + candidate, params={"include_compute": True, "include_charges": True}
        )
        assert actual.status_code == 200, actual.text
        assert actual.json()["difference"] == result["difference"]
        assert "settings" not in actual.json()["candidate"]
        details = api.get(path + candidate, params={"include_settings": True}).json()
        assert details["candidate"]["settings"] == runs.get(candidate)["request"]["evaluation"]
        assert "customer_compute" not in details["candidate"]
        assert Comparison.model_validate(legacy).candidate.settings is None
        details["candidate"]["settings"]["max_tokens"] += 1
        with pytest.raises(ValueError, match="Different evaluation settings"):
            Comparison.model_validate(details)
        details["candidate"]["settings"]["metric"] = "contains"
        with pytest.raises(ValueError, match="metric does not match"):
            Comparison.model_validate(details)

        async def check():
            async with stdio(api, settings) as client:
                history = await tool(
                    client,
                    "list_runs",
                    kind="benchmark",
                    dataset_id=aws_managed[3].source.id,
                    include_checkpoints=True,
                )
                assert history["items"] == [] and history["model_requests_made"] == 0
                scores = history["training_scores"]["items"]
                assert [s["id"] for s in scores] == [candidate, baseline]
                assert [s["original_evaluation"]["gate_passed"] for s in scores] == [False, True]
                handoff = history["checkpoint_comparison"]
                assert handoff["tool"] == "compare_models"
                compared = await tool(client, handoff["tool"], **handoff["arguments"])
                assert compared["difference"] == result["difference"]

                reply = await tool(client, "compare_models", baseline=candidate, candidate=baseline)
                assert reply["difference"]["accuracy_points"] == 100
                assert reply["baseline"] == result["candidate"]

        asyncio.run(check())
    assert runs.list() == before and not cloud.calls


def test_rechecked_model_is_explicit_and_does_not_replace_original(
    aws_managed, stopped_model, monkeypatch
):
    runs, cloud, baseline = stopped_model
    runs.rates = {
        "serving": {"ml.g6.xlarge": "1.1267", "ml.g5.xlarge": "1.408"},
        "training": {"ml.g5.xlarge": "1.408", "ml.g6.xlarge": "1.127"},
    }
    child = SavedServing(runs).submit(baseline, review_session(runs, baseline), "operator")["id"]
    for _ in range(3):
        runs.controller.tick(child)
    assert runs.get(child)["phase"] == "candidate", (
        runs.get(child)["phase"],
        runs.get(child)["progress"].get("reason"),
    )
    endpoint = next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint")
    cloud.objects[endpoint].update(
        EndpointStatus="InService",
        LastModifiedTime=cloud.objects[endpoint]["CreationTime"],
        ProductionVariants=[
            {"InstancePools": [{"InstanceType": "ml.g6.xlarge", "CurrentInstanceCount": 1}]}
        ],
    )
    runs.controller.tick(child)
    runs.controller.tick(child)
    assert runs.get(child)["phase"] == "serving"
    runs.stop(child, "tester")
    runs.controller.tick(child)
    cloud.objects.pop(endpoint)
    for _ in range(5):
        runs.controller.tick(child)
    assert runs.get(child)["phase"] == "stopped"
    candidate = second(aws_managed, monkeypatch)
    original = compare_models(runs, baseline, candidate)
    latest = compare_models(runs, baseline, candidate, latest=True)
    assert original["baseline"]["has_recheck"]
    assert original["baseline"]["evaluation_run_id"] == baseline
    assert original["baseline"]["scores"]["estimated_usd_per_correct"] is None
    assert latest["baseline"]["evaluation_run_id"] == child
    assert latest["candidate"]["evaluation_run_id"] == candidate
    assert latest["reasons"] == []
    timed = "estimated_usd_per_correct"
    combined = "estimated_usd_per_correct_with_startup"
    assert latest["difference"][timed] is not None
    base, candidate_scores = latest["baseline"]["scores"], latest["candidate"]["scores"]
    # A measured zero belongs to the recheck. Never use the original's 217518 ms.
    assert base[combined] == base[timed] and base[timed] is not None
    assert Decimal(candidate_scores[combined]) > Decimal(candidate_scores[timed])
    assert Decimal(latest["difference"][combined]) == Decimal(candidate_scores[combined]) - Decimal(
        base[combined]
    )
    update_record(runs, child, lambda v: v["result"].pop("endpoint_startup_ms"))
    partial = compare_models(runs, baseline, candidate, latest=True)
    assert partial["baseline"]["scores"][timed] == base[timed]
    assert partial["baseline"]["scores"][combined] is None
    assert partial["difference"][combined] is None
    assert compare_models(runs, baseline, candidate)["baseline"] == original["baseline"]
    with pytest.raises(Conflict, match="original"):
        compare_models(runs, child, candidate)
    assert not cloud.calls


def update_record(runs, identifier, edit):
    import json

    from faraday_compute.source_data import encode, sha

    with runs.store.connection() as db:
        raw = db.execute("SELECT body FROM managed_runs WHERE id=?", (identifier,)).fetchone()
        body = json.loads(raw["body"])
        body.pop("digest")
        edit(body)
        body["digest"] = sha(encode(body))
        db.execute("UPDATE managed_runs SET body=? WHERE id=?", (json.dumps(body), identifier))


def test_saved_customer_compute_is_checked_and_masked(aws_managed, monkeypatch, tmp_path, settings):
    from test_customer_compute import connect
    from test_managed_sagemaker import ACCOUNT

    from faraday_compute.managed_models import ManagedProfile

    runs, backend, cloud, _ = aws_managed
    path, result = connect(runs, cloud, monkeypatch, tmp_path)
    assert result.exit_code == 0
    profile = ManagedProfile.model_validate_json(path.read_bytes())
    runs.profile.customer_cloud = profile.customer_cloud
    backend.preflight()
    first, key = evaluating(aws_managed, monkeypatch)
    a = first["id"]
    runs.controller.tick(a)
    runs.stop(a, "operator")
    runs.controller.tick(a)
    cloud.objects.pop(key)
    for _ in range(5):
        runs.controller.tick(a)
    b = second(aws_managed, monkeypatch)
    # The current operator is different. Only the saved source of each score
    # should be shown, including to an MCP client.
    runs.profile.customer_cloud = None
    expected = profile.customer_cloud.summary()
    with operator(settings) as api:

        async def check():
            async with stdio(api, settings) as client:
                reply = await tool(client, "compare_models", baseline=a, candidate=b)
                assert ACCOUNT not in str(reply)
                assert reply["baseline"]["customer_compute"] == expected
                assert reply["candidate"]["customer_compute"] == expected

        asyncio.run(check())
    update_record(runs, b, lambda run: run["customer_compute"].update(reference_suffix="9999"))
    with pytest.raises(Conflict, match="original compute account"):
        compare_models(runs, a, b)
    assert not cloud.calls


def test_old_records_missing_proof_and_access_fail_closed(stopped_model, aws_managed, monkeypatch):
    from faraday_compute.source_eligibility import SourceBlocked

    runs, cloud, a = stopped_model
    b = second(aws_managed, monkeypatch)
    update_record(runs, b, lambda body: body.pop("workflow"))
    original = compare_models(runs, a, b)
    assert original["reasons"] == ["missing_grader"]
    assert original["difference"] is None and original["candidate"]["scores"]["passed"] > 0

    def withdrawn(*args, **kwargs):
        raise SourceBlocked("Consent withdrawn")

    monkeypatch.setattr(runs.drafts.eligibility, "require", withdrawn)
    with pytest.raises(SourceBlocked):
        compare_models(runs, a, b)
    assert not cloud.calls


@pytest.mark.parametrize(
    "field,issue",
    [
        ("metric", "unverified_receipt"),
        ("min_score", "unverified_receipt"),
        ("dataset_sha256", "different_tests"),
        ("passed", "missing_scores"),
        ("gate_passed", "unverified_receipt"),
    ],
)
def test_inconsistent_report_is_never_ranked(stopped_model, aws_managed, monkeypatch, field, issue):
    runs, cloud, a = stopped_model
    b = second(aws_managed, monkeypatch)
    value = {
        "metric": "contains",
        "min_score": 0.7,
        "passed": True,
        "gate_passed": 1,
        "dataset_sha256": "4" * 64,
    }[field]
    update_record(runs, b, lambda body: body["result"]["evaluation"].update({field: value}))
    blocked = compare_models(runs, a, b)
    assert blocked["difference"] is None and issue in blocked["reasons"]
    assert not cloud.calls


def test_cross_workspace_and_journal_integrity(stopped_model, aws_managed, monkeypatch):
    runs, cloud, a = stopped_model
    b = second(aws_managed, monkeypatch)
    with runs.store.connection() as db:
        db.execute(
            "UPDATE managed_operations SET body='{}' WHERE name='evaluation' AND run_id=?", (b,)
        )
    with pytest.raises(Conflict, match="integrity"):
        compare_models(runs, a, b)
    with runs.store.connection() as db:
        db.execute("UPDATE managed_runs SET tenant='elsewhere' WHERE id=?", (b,))
    with pytest.raises(KeyError):
        compare_models(runs, a, b)
    assert not cloud.calls


@pytest.mark.parametrize("issue", ["same_weights", "different_graders", "different_settings"])
def test_never_rank_duplicates_and_unmatched_runs(stopped_model, aws_managed, monkeypatch, issue):
    runs, cloud, a = stopped_model
    b = second(aws_managed, monkeypatch)

    def edit(body):
        if issue == "same_weights":
            body["result"]["artifact"]["model_sha256"] = runs.journal.get(a)["result"]["artifact"][
                "model_sha256"
            ]
        elif issue == "different_graders":
            body["workflow"]["harness_sha256"] = "f" * 64
        else:
            body["request"]["evaluation"]["max_tokens"] += 1

    update_record(runs, b, edit)
    r = compare_models(runs, a, b)
    assert issue in r["reasons"] and r["difference"] is None
    if issue == "different_settings":
        assert (
            r["candidate"]["settings"]["max_tokens"] == r["baseline"]["settings"]["max_tokens"] + 1
        )
    assert not cloud.calls


def test_cli_and_invalid_remote_difference(stopped_model, aws_managed, monkeypatch, settings):
    import json

    from typer.testing import CliRunner

    from faraday_compute.checkpoint_comparison import Comparison
    from faraday_compute.cli import app

    runs, cloud, a = stopped_model
    b = second(aws_managed, monkeypatch)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
    reply = CliRunner().invoke(app, ["managed", "compare-models", a, b, "--latest"])
    assert reply.exit_code == 0, (reply.output, reply.exception)
    data = json.loads(reply.stdout)
    assert data["latest"] and data["difference"]["accuracy_points"] == 0
    assert data["difference"]["estimated_usd_per_correct"] is None
    charge = data["candidate"]["scores"]["serving_charge"]
    assert charge["run_id"] == b and charge["recorded_charge_usd"] is None
    data["candidate"]["receipt_verified"] = False
    with pytest.raises(ValueError, match="Serving charge does not match"):
        Comparison.model_validate(data)
    data["candidate"]["scores"].pop("serving_charge")
    with pytest.raises(ValueError, match="Inconsistent comparison evidence"):
        Comparison.model_validate(data)
    assert not cloud.calls


@pytest.mark.parametrize("change", ["serving_precision", "serving_attention", "serving_digest"])
def test_launch_configuration_is_pinned(stopped_model, aws_managed, monkeypatch, change):
    runs, cloud, a = stopped_model
    if change == "serving_digest":
        runs.serving_digest = "sha256:" + "c" * 64
    else:
        runs.profile.name = "other-profile"
        if change == "serving_precision":
            runs.profile.compute.aws.serving_precision = "int4"
        else:
            runs.profile.compute.aws.serving_attention = "sdpa"
    b = second(aws_managed, monkeypatch)
    r = compare_models(runs, a, b)
    assert r["baseline"]["receipt_verified"] and r["candidate"]["receipt_verified"]
    assert r["difference"] is None and r["reasons"] == ["different_settings"]
    assert not cloud.calls


def test_evaluation_without_recorded_workers_cannot_be_ranked(
    stopped_model, aws_managed, monkeypatch
):
    runs, cloud, a = stopped_model
    b = second(aws_managed, monkeypatch)
    with runs.store.connection() as db:
        db.execute("DELETE FROM managed_operations WHERE name='candidate/Model'")
    r = compare_models(runs, a, b)
    assert r["difference"] is None and r["reasons"] == ["unverified_receipt"]
    assert not cloud.calls


def test_kubernetes_launch_uses_recorded_job_and_controls(settings):
    from types import SimpleNamespace

    from test_managed_kube import setup

    from faraday_compute.checkpoint_comparison import _worker

    backend, _, run = setup(settings)
    limits = dict(
        model="managed-" + run["id"],
        expires_at=1800000000,
        max_input_tokens=1024,
        max_output_tokens=160,
        generation_timeout_seconds=10,
    )

    def identify():
        resources = backend.resources(run, "candidate", {"limits.json": limits}, 60, token="x" * 48)
        run["result"]["candidate_operations"] = resources

        def operation(_db, run_id, name):
            assert run_id == run["id"]
            doc = next(r for r in resources if "candidate/" + r["kind"] == name)
            return {"contract": doc, "state": "observed", "receipt": {"uid": "test"}}

        runs = SimpleNamespace(journal=SimpleNamespace(operation=operation))
        return _worker(runs, None, run, "kubernetes")

    original = identify()
    assert original
    limits["expires_at"] += 100
    assert identify() == original
    limits["max_input_tokens"] += 100
    assert identify() != original
    del limits["max_input_tokens"]
    assert identify() is None


def test_damaged_worker_journal_is_an_integrity_error(stopped_model, aws_managed, monkeypatch):
    runs, cloud, a = stopped_model
    b = second(aws_managed, monkeypatch)
    with runs.store.connection() as db:
        db.execute(
            "UPDATE managed_operations SET body='{}' WHERE run_id=? AND name='candidate/Model'",
            (b,),
        )
    with pytest.raises(Conflict, match="integrity"):
        compare_models(runs, a, b)
    assert not cloud.calls


@pytest.fixture
def three_checkpoints(aws_managed, stopped_model, monkeypatch):
    runs, cloud, a = stopped_model
    runs.rates = {
        "serving": {"ml.g6.xlarge": "1.1267", "ml.g5.xlarge": "1.408"},
        "training": {"ml.g5.xlarge": "1.408", "ml.g6.xlarge": "1.127"},
    }
    # Fit three synthetic exports under the test profile's $10 reservation limit.
    compact = (
        *aws_managed[:3],
        aws_managed[3].model_copy(
            update={"max_training_usd": Decimal("1.50"), "max_serving_usd": Decimal("1.50")}
        ),
    )
    b = second(compact, monkeypatch)
    runs.stop(b, "tester")
    runs.controller.tick(b)
    cloud.objects.pop(next(k for k in cloud.objects if isinstance(k, tuple) and k[0] == "endpoint"))
    for _ in range(5):
        runs.controller.tick(b)
    c = second(compact, monkeypatch, passing=False, name="alternate")
    return runs, cloud, a, b, c


def test_checkpoint_table(three_checkpoints, monkeypatch, settings):
    """The HTTP, CLI and MCP reports agree with the original pairs without new dispatch."""
    import json
    from uuid import UUID

    from typer.testing import CliRunner

    from faraday_compute.cli import app

    runs, cloud, a, b, c = three_checkpoints
    before = runs.list()
    path = f"/v1/trained-models/{a}/comparisons"
    with operator(settings) as api:
        policy = {
            "expected_revision": 0,
            "limit_usd": "20",
            "reset_day": 1,
            "storage_reserve_usd": "0",
            "projects": [],
        }
        assert api.post("/v1/workspace-budget", json=policy).status_code == 200
        balance = api.get("/v1/workspace-budget").json()
        for ids in ([b], [a, b], [b, str(UUID(b))], [uuid4().hex for _ in range(10)]):
            assert api.get(path, params={"candidate": ids}).status_code == 422
        missing = api.get(path, params={"candidate": [b, uuid4().hex]})
        assert missing.status_code == 404 and "scores" not in missing.text
        legacy = api.get(path, params={"candidate": [c, b], "latest": True})
        assert legacy.status_code == 200 and "with_startup" not in legacy.text
        assert "customer_compute" not in legacy.text
        page = api.get(
            path,
            params={
                "candidate": [c, b],
                "latest": True,
                "include_compute": True,
                "include_charges": True,
                "include_settings": True,
            },
        )
        assert page.status_code == 200, page.text
        table = page.json()
        assert table["latest"] and table["baseline"]["run_id"] == a
        assert [r["candidate"]["run_id"] for r in table["rows"]] == [c, b]
        assert [r["difference"]["accuracy_points"] for r in table["rows"]] == [-100, 0]
        assert "approved" not in page.text
        assert table["rows"][0]["candidate"]["gate_passed"] is False
        combined = "estimated_usd_per_correct_with_startup"
        assert table["baseline"]["scores"][combined] is None  # No saved rate
        assert table["rows"][0]["candidate"]["scores"][combined] is None  # No passes
        priced = table["rows"][1]["candidate"]["scores"]
        assert Decimal(priced[combined]) > Decimal(priced["estimated_usd_per_correct"])
        assert table["rows"][1]["difference"][combined] is None
        for row, key in zip(table["rows"], [c, b], strict=True):
            pair = compare_models(runs, a, key, latest=True)
            assert (
                all(pair[k] == v for k, v in row.items()) and pair["baseline"] == table["baseline"]
            )

        async def check():
            async with stdio(api, settings) as client:
                inputs = dict(baseline=a, candidate=c, latest=True)
                got = await tool(client, "compare_models", additional_candidates=[b], **inputs)
                assert got["rows"] == table["rows"] and got["baseline"] == table["baseline"]
                for extra in ([a], [c], [uuid4().hex], [uuid4().hex for _ in range(9)]):
                    await refused(client, "compare_models", additional_candidates=extra, **inputs)

        asyncio.run(check())
        monkeypatch.setenv("FARADAY_DATA_DIR", str(settings.data_dir))
        monkeypatch.setenv("FARADAY_TENANT", settings.tenant)
        args = ["managed", "compare-models", a, c, "--also", b, "--latest"]
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, (result.output, result.exception)
        assert json.loads(result.stdout)["rows"] == table["rows"]
        again = api.get("/v1/workspace-budget").json()
        for k in ("revision", "recorded_usd", "available_usd", "held_usd"):
            assert again[k] == balance[k]
        assert runs.list() == before and not cloud.calls


def test_checkpoint_table_rejects_modified_cost_latency_order_or_identity(three_checkpoints):
    from copy import deepcopy

    from faraday_compute.checkpoint_comparison import ComparisonTable, compare_many
    from faraday_compute.mcp import serving
    from faraday_compute.mcp.operator import Problem

    runs, _, a, b, c = three_checkpoints
    table = compare_many(runs, a, [c, b], latest=True)
    for target in (
        "p50_ms",
        "estimated_usd_per_correct",
        "estimated_usd_per_correct_with_startup",
        "accuracy_points",
    ):
        bad = deepcopy(table)
        bad["rows"][1]["difference"][target] = "999"
        with pytest.raises(ValueError):
            ComparisonTable.model_validate(bad)
    tampered = deepcopy(table)
    tampered["rows"][0]["candidate"]["scores"]["p95_ms"] = -1
    with pytest.raises(ValueError):
        ComparisonTable.model_validate(tampered)
    with pytest.raises(ValueError, match="Repeated model"):
        ComparisonTable.model_validate({**table, "rows": [table["rows"][0]] * 2})

    combined = "estimated_usd_per_correct_with_startup"
    for timed in (None, "0.01"):
        bad = deepcopy(table)
        scores = bad["baseline"]["scores"]
        scores["estimated_usd_per_correct"] = timed
        scores[combined] = "0.001"
        with pytest.raises(ValueError, match="Inconsistent startup"):
            ComparisonTable.model_validate(bad)

    class WrongOrder:
        async def request(self, path):
            return {**table, "rows": table["rows"][::-1]}

    with pytest.raises(Problem, match="mismatch"):
        asyncio.run(
            serving.compare_models(
                WrongOrder(),
                serving.Compare(baseline=a, candidate=c, latest=True, additional_candidates=[b]),
            )
        )

    class WrongWorkspace:
        workspace = "home"

        async def request(self, path):
            bad = deepcopy(table)
            bad["rows"][1]["candidate"]["customer_compute"] = {
                "owner": "customer",
                "provider": "aws",
                "reference_suffix": "1234",
                "workspace": "ws-" + "a" * 16,
            }
            return bad

    with pytest.raises(Problem, match="another workspace"):
        asyncio.run(
            serving.compare_models(
                WrongWorkspace(),
                serving.Compare(baseline=a, candidate=c, latest=True, additional_candidates=[b]),
            )
        )


def test_checkpoint_table_excludes_unmatched_scores_and_refuses_denied_models(
    three_checkpoints, monkeypatch
):
    from faraday_compute.checkpoint_comparison import compare_many
    from faraday_compute.source_eligibility import SourceBlocked

    runs, cloud, a, b, c = three_checkpoints
    update_record(runs, c, lambda body: body.pop("workflow"))
    matching, unmatched = compare_many(runs, a, [b, c])["rows"]
    assert matching["difference"] and not matching["reasons"]
    assert unmatched["difference"] is None and unmatched["reasons"] == ["missing_grader"]
    assert unmatched["candidate"]["scores"]["passed"] == 0

    original_access = runs.artifact_access
    seen = []

    def access(run, **kwargs):
        seen.append(run["id"])
        if run["id"] == c:
            raise SourceBlocked("Consent withdrawn")
        return original_access(run, **kwargs)

    monkeypatch.setattr(runs, "artifact_access", access)
    with pytest.raises(SourceBlocked):
        compare_many(runs, a, [b, c])
    assert seen == [a, b, c]
    assert not cloud.calls


@pytest.mark.parametrize(
    ("passed", "unit"),
    [(0, None), (3, "0.00000033333"), (64, "0.00000001563")],
)
def test_recorded_unit_price_requires_an_isolated_session(passed, unit):
    from faraday_compute.checkpoint_charges import ServingCharge

    receipt = dict(
        run_id=uuid4().hex,
        status="recorded",
        revision=1,
        held_usd="0.000000",
        recorded_charge_usd="0.000001",
    )
    assert ServingCharge(scope="evaluation", **receipt).per_correct(passed) == unit
    assert ServingCharge(scope="session", **receipt).per_correct(passed) is None
