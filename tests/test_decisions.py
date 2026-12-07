import copy
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.decision_models import DecisionPolicy, ModelEconomics
from faraday_compute.decisions import DecisionService, estimate_cost, score_report, wilson_interval
from faraday_compute.learning_demo import demo_inputs
from faraday_compute.portability import HTTPCompleter
from faraday_compute.portable_runtime import content_digest
from faraday_compute.store import Conflict


def policy():
    return DecisionPolicy(
        name="example-comparison",
        price_date="2026-12-07",
        price_source="Synthetic unit-test rates, not a vendor quote",
        monthly_tasks=10000,
        min_score=0.9,
        min_samples=30,
        assumptions_reviewed=True,
        models=[
            dict(
                target=name,
                model=name,
                model_revision="v1",
                category=category,
                input_usd_per_million=rate,
                output_usd_per_million=rate,
            )
            for name, category, rate in [
                ("frontier", "frontier_api", 10),
                ("private", "open_base", 1),
            ]
        ],
    )


def report_and_policy():
    content = policy().model_dump(mode="json")
    record = {"id": "p", "digest": content_digest(content), "content": content}
    summary = {
        "total": 100,
        "passed": 95,
        "score": 0.95,
        "errors": 0,
        "critical_failures": [],
        "latency_ms": {"p50": 100, "p95": 200},
        "tokens": {"prompt": 100000, "completion": 10000},
        "usage_complete": True,
        "slices": {"general": {"total": 100, "passed": 95, "score": 0.95}},
    }
    report = {
        "id": "r",
        "transport": "http",
        "evidence_kind": "customer",
        "evaluation_split": "test",
        "decision_policy_digest": record["digest"],
        "coverage": {"gate_reasons": []},
        "targets": {
            name: {
                "model": name,
                "model_revision": "v1",
                "baseline": copy.deepcopy(summary),
                "with_lessons": copy.deepcopy(summary),
                "new_failures": [],
            }
            for name in ("frontier", "private")
        },
    }
    return report, record


def test_cost_includes_idle_compute_without_double_counting():
    report, _ = report_and_policy()
    economics = ModelEconomics(
        target="private",
        model="private",
        model_revision="v1",
        category="open_base",
        input_usd_per_million=1,
        output_usd_per_million=2,
        retry_factor=2,
        scoring_usd_per_attempt=0.01,
        gpu_hourly_usd=2,
        gpu_count=2,
        provisioned_hours_per_month=100,
        productive_hours_per_month=25,
        other_monthly_usd=100,
        training_usd=100,
        amortization_tasks=1000,
        review_minutes_baseline=1,
        reviewer_hourly_usd=60,
    )
    cost = estimate_cost(report["targets"]["private"]["baseline"], "baseline", economics, 10000)
    assert cost["usd_per_task"] == pytest.approx(0.0024 + 0.02 + 0.04 + 0.01 + 0.1 + 1)
    assert cost["idle_compute_usd_per_task"] == pytest.approx(0.03)
    assert cost["usd_per_success"] == pytest.approx(cost["usd_per_task"] / 0.95)


def test_missing_usage_and_zero_success_are_unknown_not_free():
    report, record = report_and_policy()
    summary = report["targets"]["private"]["baseline"]
    summary["usage_complete"] = False
    model = DecisionPolicy.model_validate(record["content"]).models[1]
    assert estimate_cost(summary, "baseline", model, 10000)["usd_per_task"] is None
    summary.update(usage_complete=True, passed=0)
    assert estimate_cost(summary, "baseline", model, 10000)["usd_per_success"] is None


def test_qualified_scorecard_can_choose_api_or_private_without_deploying():
    report, record = report_and_policy()
    card = score_report(report, record)
    assert card["recommendation"]["action"] == "use_open_base"
    assert card["production_changed"] is False
    for arm in ("baseline", "with_lessons"):
        report["targets"]["private"][arm]["critical_failures"] = ["critical-case"]
    assert score_report(report, record)["recommendation"]["action"] == "use_frontier_api"


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("transport", "fixture", "simulated_evidence"),
        ("evidence_kind", "synthetic", "not_customer_evidence"),
        ("evaluation_split", "development", "not_final_test"),
        ("decision_policy_digest", None, "policy_not_bound_before_comparison"),
    ],
)
def test_unqualified_evidence_never_makes_a_production_recommendation(field, value, reason):
    report, record = report_and_policy()
    report[field] = value
    recommendation = score_report(report, record)["recommendation"]
    assert recommendation["selected"] is None
    assert reason in recommendation["reasons"]


def test_quality_latency_revision_and_cost_gates_fail_closed():
    report, record = report_and_policy()
    record["content"].update(
        max_p95_ms=100, max_usd_per_success=0.00001, min_confidence_lower_bound=0.99
    )
    for target in report["targets"].values():
        target["model_revision"] = None
        target["new_failures"] = ["regression"]
        target["baseline"]["errors"] = 1
    card = score_report(report, record)
    assert card["recommendation"]["action"] == "review_failures"
    assert all(not row["criteria_passed"] for row in card["rows"])
    assert {"model_revision_not_verified", "cost_over_budget", "latency_over_limit"} <= set(
        card["rows"][0]["reasons"]
    )


def test_wilson_interval_small_and_large_samples():
    assert wilson_interval(0, 0) == [0, 1]
    assert wilson_interval(1, 1)[0] == pytest.approx(0.20655, abs=0.0001)
    assert wilson_interval(95, 100) == pytest.approx([0.88825, 0.97846], abs=0.0001)


def test_saved_policy_is_immutable_tenant_bound_and_checked_before_calls(settings):
    service = DecisionService(settings)
    saved = service.create_policy(policy())
    assert service.create_policy(policy()) == saved
    _, suite, targets = demo_inputs()
    with pytest.raises(ValueError, match="targets and revisions"):
        service.bind(saved["id"], targets, suite)
    with pytest.raises(Conflict, match="another tenant"):
        DecisionService(replace(settings, tenant="another"))
    with service.store.connection() as db:
        body = copy.deepcopy(saved)
        body["content"]["monthly_tasks"] = 1
        db.execute("UPDATE decision_records SET body=? WHERE id=?", (json.dumps(body), saved["id"]))
    with pytest.raises(Conflict, match="integrity"):
        service.get("policies", saved["id"])


def test_decision_api_requires_auth_and_explicit_cost_review(settings):
    with TestClient(create_app(settings)) as client:
        assert client.get("/v1/decisions/policies").status_code == 401
        assert client.post("/v1/decisions/scorecards", json={}).status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        body = policy().model_dump(mode="json")
        assert (
            client.post(
                "/v1/decisions/policies", json={**body, "assumptions_reviewed": 1}
            ).status_code
            == 422
        )
        response = client.post("/v1/decisions/policies", json=body)
        assert response.status_code == 201
        assert response.headers["cache-control"] == "no-store"
        assert len(client.get("/v1/decisions/policies").json()) == 1


def test_http_usage_missing_is_explicitly_unknown(monkeypatch):
    _, _, spec = demo_inputs()
    for target in spec.targets:
        monkeypatch.setenv(target.api_key_env, "unit-test-key")
    caller = HTTPCompleter(spec)

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, _):
            return b'{"choices":[{"message":{"content":"ok"}}]}'

    monkeypatch.setattr(caller.opener, "open", lambda *a, **k: Response())
    assert caller(spec.targets[0], []).usage_reported is False
