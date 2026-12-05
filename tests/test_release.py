import pytest

from faraday_compute.models import EvaluationSpec
from faraday_compute.store import Conflict


def report_for(evaluation, score=1.0):
    return {
        "schema_version": 1,
        "model": evaluation.served_model_name,
        "dataset_sha256": evaluation.dataset_sha256,
        "metric": evaluation.metric,
        "total": 10,
        "passed": int(score * 10),
        "errors": 0,
        "score": score,
        "min_score": evaluation.min_score,
        "gate_passed": score >= evaluation.min_score,
        "latency_ms": {"p50": 10, "p95": 20},
        "tokens": {"prompt": 50, "completion": 10},
    }


def candidate(service, model, evaluation):
    model_plan = service.create(model)
    spec = EvaluationSpec.model_validate(
        {**evaluation.model_dump(), "target_namespace": model_plan["namespace"]}
    )
    return model_plan, service.create(spec), spec


def test_release_check_rejects_unrelated_evaluation(service, model, evaluation):
    model_plan = service.create(model)
    eval_plan = service.create(evaluation)
    with pytest.raises(Conflict, match="does not target"):
        service.release_check(model_plan["id"], eval_plan["id"])


def test_release_requires_quality_and_live_readiness(
    service, model, evaluation, driver, monkeypatch
):
    model_plan, eval_plan, spec = candidate(service, model, evaluation)
    service.store.save_report(eval_plan["id"], report_for(spec))
    result = service.release_check(model_plan["id"], eval_plan["id"])
    assert result["eligible"] is False and "ready" in result["reasons"][0]
    monkeypatch.setattr(driver, "observe", lambda _: {"phase": "ready"})
    result = service.release_check(model_plan["id"], eval_plan["id"])
    assert result["eligible"] is True and result["production_changed"] is False


def test_release_rejects_regression(service, model, evaluation, driver, monkeypatch):
    evaluation = evaluation.model_copy(update={"min_score": 0.5})
    model_plan, eval_plan, spec = candidate(service, model, evaluation)
    service.store.save_report(eval_plan["id"], report_for(spec, 0.8))
    baseline = service.create(evaluation)
    service.store.save_report(baseline["id"], report_for(evaluation))
    monkeypatch.setattr(driver, "observe", lambda _: {"phase": "ready"})
    result = service.release_check(model_plan["id"], eval_plan["id"], baseline["id"])
    assert result["eligible"] is False and "regressed" in result["reasons"][0]


def test_report_is_collected_once_and_retained(service, evaluation, driver, monkeypatch):
    plan = service.create(evaluation)
    calls = []

    def collect(_):
        calls.append(True)
        return report_for(evaluation)

    monkeypatch.setattr(driver, "report", collect, raising=False)
    assert service.results(plan["id"])["gate_passed"]
    assert service.results(plan["id"])["gate_passed"]
    assert len(calls) == 1
    assert service.store.events(plan["id"])[-1]["action"] == "report_collected"
