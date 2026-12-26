"""Compare complete saved scores without replaying a request or exposing task content."""

import asyncio

from test_dataset_history import comparison as comparison
from test_dataset_history import url
from test_inference import wire as wire
from test_managed_sagemaker import aws_managed as aws_managed
from test_workflow_costs import reconcile
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.inference_budget import ReconcileCharge


def test_warmup_can_reverse_the_price_order(comparison, wire, settings):
    """Re-read one ledger, including corrections, without issuing another request."""
    service, env, dataset, _ = comparison
    spec = EnvironmentBenchmark(
        models=["large", "small"], protocol="direct_answer", max_cases=4, warmup_cases=1
    )
    report = service.run(env, spec)
    run = report["id"]
    query = dict(run_id=run, baseline="large", candidate_run_id=run, candidate="small")
    assert len(wire["requests"]) == 10

    def charge(entry, value):
        service.inference.budgets.reconcile(
            entry["id"],
            ReconcileCharge(
                charge_usd=value,
                evidence_ref="Synthetic order test",
                expected_revision=entry["budget"]["revision"],
            ),
        )

    for entry in report["request_evidence"]:
        if entry["endpoint"] == "large":
            charge(entry, "0.004")
        elif entry["phase"] == "measured":
            charge(entry, "0.002")
        else:
            pending = entry

    with operator(settings) as api:

        def read():
            return api.get(url(dataset) + "/changes", params=query).raise_for_status().json()

        partial = read()["metrics"]
        assert partial["recorded_usd"]["candidate"] is None
        assert partial["warmup_usd"] == dict(baseline="0.004000", candidate=None, delta=None)
        assert partial["measured_usd_per_correct"] == dict(
            baseline="0.004000", candidate="0.002000", delta="-0.002000"
        )
        charge(pending, "0.028")
        complete = read()
        costs = complete["metrics"]
        assert costs["usd_per_correct"] == dict(
            baseline="0.005000", candidate="0.009000", delta="0.004000"
        )
        assert costs["measured_usd_per_correct"] == partial["measured_usd_per_correct"]
        assert costs["warmup_usd"]["delta"] == "0.024000"
        assert costs["measured_usd"] == dict(
            baseline="0.016000", candidate="0.008000", delta="-0.008000"
        )

        async def check_mcp():
            async with stdio(api, settings) as client:
                pair = await tool(client, "compare_results", dataset_id=dataset, **query)
                assert pair["metrics"] == costs and pair["model_requests_made"] == 0
                history = await tool(client, "list_runs", kind="benchmark", dataset_id=dataset)
                assert history["model_requests_made"] == 0
                for row in history["items"][0]["rows"]:
                    side = "baseline" if row["endpoint"] == "large" else "candidate"
                    for key in ("measured_usd_per_correct", "measured_usd", "warmup_usd"):
                        assert row[key] == costs[key][side]

        asyncio.run(check_mcp())
        latest = service.report(run)
        entry = next(
            e
            for e in latest["request_evidence"]
            if e["phase"] == "measured" and e["endpoint"] == "small"
        )
        charge(entry, "0.014")
        corrected = read()["metrics"]
        assert corrected["measured_usd_per_correct"]["delta"] == "0.001000"
        assert corrected["warmup_usd"] == costs["warmup_usd"]
    assert len(wire["requests"]) == 10


def test_explain_same_score_across_runs(comparison, wire, settings):
    service, env, dataset, other = comparison
    spec = EnvironmentBenchmark(
        models=["small"], protocol="direct_answer", max_cases=4, warmup_cases=1, repetitions=2
    )
    inputs = [t["input"] for t in service.artifacts.tasks(env, "dev")[:4]]
    correct = wire["responder"]
    misses = {0, 1}

    def answer(request):
        result = correct(request)
        if inputs.index(request["messages"][0]["content"]) in misses:
            result["choices"][0]["message"]["content"] = "injected-miss"
        return result

    wire["responder"] = answer
    initial = service.run(env, spec)
    misses = {1, 2}
    new = service.run(env, spec.model_copy(update={"models": ["large"]}))
    short = service.run(env, spec.model_copy(update={"models": ["large"], "max_cases": 2}))
    service.inference.set_enabled("small", False)
    query = dict(
        run_id=initial["id"], baseline="small", candidate_run_id=new["id"], candidate="large"
    )
    path = url(dataset) + "/changes"
    assert len(wire["requests"]) == 23

    async def check_mcp(api, expected):
        async with stdio(api, settings) as client:
            result = await tool(client, "compare_results", dataset_id=dataset, **query)
            assert result == {**expected, "compute_target": "default", "workspace_id": "home"}
            await refused(client, "compare_results", **query)
            await refused(client, "compare_results", dataset_id=other, **query)

    with operator(settings) as api:
        changes = api.get(path, params=query).raise_for_status().json()
        assert changes["counts"] == dict(fixed=2, regressed=2, both_missed=2, both_passed=2)
        assert changes["trials"] == 8 and changes["unique_tasks"] == 4
        assert len(changes["items"]) == 6 and changes["model_requests_made"] == 0
        assert {item["repetition"] for item in changes["items"]} == {1, 2}
        assert not any(
            text in str(changes)
            for text in ("Review order", "expected", "injected-miss", "canary", "base_url")
        )
        assert api.get(url(other) + "/changes", params=query).status_code == 404
        for override in [
            {"candidate_run_id": short["id"]},
            {"candidate": "missing"},
            {"candidate_run_id": initial["id"], "candidate": "small"},
        ]:
            assert api.get(path, params={**query, **override}).status_code == 409
        asyncio.run(check_mcp(api, changes))
    assert len(wire["requests"]) == 23


def test_same_run_and_missing_responses(comparison, wire, settings):
    service, env, dataset, _ = comparison
    spec = EnvironmentBenchmark(models=["small", "large"], protocol="direct_answer", max_cases=2)
    initial = service.run(env, spec)
    wire["status"] = 503
    broken = service.run(env, spec)
    path = url(dataset) + "/changes"
    with operator(settings) as api:
        query = dict(
            run_id=initial["id"],
            baseline="small",
            candidate_run_id=initial["id"],
            candidate="large",
        )
        clean = api.get(path, params=query).raise_for_status().json()
        assert clean["counts"]["both_passed"] == 2 and not clean["items"]
        query["candidate_run_id"] = broken["id"]
        assert api.get(path, params=query).status_code == 409


def test_saved_deltas_use_reconciled_charges_and_reverse_with_selection(comparison, wire, settings):
    service, env, dataset, _ = comparison
    spec = EnvironmentBenchmark(
        models=["small"], protocol="direct_answer", max_cases=3, warmup_cases=1
    )
    baseline = service.run(env, spec)
    correct = wire["responder"]
    first = service.artifacts.tasks(env, "dev")[0]["input"]

    def with_miss(request):
        response = correct(request)
        if request["messages"][0]["content"] == first:
            response["choices"][0]["message"]["content"] = "injected-miss"
        return response

    wire["responder"] = with_miss
    candidate = service.run(
        env,
        spec.model_copy(update={"models": ["large"], "requests_per_minute": {"large": 6000}}),
    )
    count = len(wire["requests"])
    path = url(dataset) + "/changes"
    query = dict(
        run_id=baseline["id"], baseline="small", candidate_run_id=candidate["id"], candidate="large"
    )
    reverse = dict(
        run_id=candidate["id"], baseline="large", candidate_run_id=baseline["id"], candidate="small"
    )

    with operator(settings) as api:
        reconcile(service, baseline)
        before = api.get(path, params=query).raise_for_status().json()
        assert before["cost_scope"] == "recorded_model_charges"
        assert before["provider_verified"] is before["includes_full_operating_cost"] is False
        assert before["warmup_trials_per_model"] == 1 and before["trials"] == 3
        assert before["baseline_requests_per_minute"] is None
        assert before["candidate_requests_per_minute"] == 6000
        history = api.get(url(dataset)).raise_for_status().json()
        assert history["items"][0]["rows"][0]["requests_per_minute"] == 6000
        metrics = before["metrics"]
        assert metrics["recorded_usd"] == dict(baseline="0.060000", candidate=None, delta=None)
        assert metrics["usd_per_correct"] == dict(baseline="0.020000", candidate=None, delta=None)
        assert metrics["pass_rate"] == dict(baseline=1, candidate=2 / 3, delta=-1 / 3)
        assert metrics["tokens"]["delta"] == 0 and metrics["tokens"]["baseline"] > 0
        reconcile(service, candidate)
        final = api.get(path, params=query).raise_for_status().json()
        assert final["metrics"]["recorded_usd"]["delta"] == "0.000000"
        assert final["metrics"]["usd_per_correct"] == dict(
            baseline="0.020000", candidate="0.030000", delta="0.010000"
        )
        other = api.get(path, params=reverse).raise_for_status().json()
        assert other["baseline_requests_per_minute"] == 6000
        assert other["candidate_requests_per_minute"] is None
        for key, metric in final["metrics"].items():
            back = other["metrics"][key]
            assert back["baseline"] == metric["candidate"]
            assert back["candidate"] == metric["baseline"]
            assert float(back["delta"]) == -float(metric["delta"])

        async def read():
            async with stdio(api, settings) as client:
                return await tool(client, "compare_results", dataset_id=dataset, **query)

        saved = asyncio.run(read())
        assert saved["metrics"] == final["metrics"]
        assert saved["candidate_requests_per_minute"] == 6000
    assert len(wire["requests"]) == count


def test_no_passes_have_no_price_per_correct(comparison, wire, settings):
    service, env, dataset, _ = comparison
    spec = EnvironmentBenchmark(models=["small"], protocol="direct_answer", max_cases=2)
    before = service.run(env, spec)
    wire["responder"] = lambda _: {
        "choices": [{"message": {"content": "miss"}, "finish_reason": "stop"}],
        "usage": wire["usage"],
    }
    after = service.run(env, spec.model_copy(update={"models": ["large"]}))
    for report in (before, after):
        reconcile(service, report)
    with operator(settings) as api:
        query = dict(
            run_id=before["id"], baseline="small", candidate_run_id=after["id"], candidate="large"
        )
        summary = api.get(url(dataset) + "/changes", params=query).raise_for_status().json()
        assert summary["metrics"]["pass_rate"]["delta"] == -1
        assert summary["metrics"]["recorded_usd"]["candidate"] == "0.020000"
        assert summary["metrics"]["usd_per_correct"] == dict(
            baseline="0.010000", candidate=None, delta=None
        )
