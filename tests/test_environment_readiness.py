import json
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from test_environment_runs import choices, finished, submit
from test_environment_runs import paused as paused
from test_environments import benchmark as benchmark
from test_environments import environment as environment

from faraday_compute.api import create_app
from faraday_compute.environment_checks import ComparisonAdmission
from faraday_compute.environment_runs import ComparisonRuns
from faraday_compute.inference_budget import BudgetState
from faraday_compute.inference_models import InferenceEndpoint


def body(service, manifest, spec=None):
    plan = service.plan(manifest["id"], spec or choices())
    return {**plan["spec"], "approved": True, "approved_plan": plan["approval_digest"]}


def test_preview_reports_worker_readiness_without_changing_approval_or_dispatch(
    benchmark, settings
):
    service, manifest, calls, _ = benchmark
    expected = service.plan(manifest["id"], choices())
    with TestClient(
        create_app(settings), headers={"Authorization": f"Bearer {settings.token}"}
    ) as client:
        preview = client.post(
            f"/v1/environments/{manifest['id']}/benchmark-plan", json=expected["spec"]
        ).json()
        assert preview["worker"]["accepting"] and preview["worker"]["available_slots"] == 4
        assert preview["worker"]["checked_at"]
        assert preview["approval_digest"] == expected["approval_digest"]
        assert preview["digest"] == expected["digest"]
        assert not calls and not service.reports() and not preview["issues"]


@pytest.mark.parametrize(
    "change,code",
    [
        ("paused", "endpoint_paused"),
        ("credential", "credential_missing"),
        ("budget", "budget_paused"),
        ("tools", "native_tools"),
        ("allowance", "request_allowance"),
    ],
)
def test_preview_has_specific_safe_reasons(benchmark, monkeypatch, change, code):
    service, manifest, calls, _ = benchmark
    spec = choices()
    if change == "paused":
        service.inference.set_enabled("baseline", False)
    elif change == "credential":
        monkeypatch.delenv("ENV_TEST_KEY")
    elif change == "budget":
        service.inference.budgets.set_state("workflow", BudgetState(enabled=False, reason="test"))
    elif change == "tools":
        spec = choices(protocol="native_tools")
    else:
        config = service.inference.endpoint("baseline")["config"]
        config.update(name="limited", limits={"max_requests": 1})
        service.inference.register(InferenceEndpoint.model_validate(config))
        spec = choices(models=["limited"])
    plan = service.plan(manifest["id"], spec)
    assert code in {i["code"] for i in plan["issues"]}
    assert all(i["message"] and i["next_step"] for i in plan["issues"])
    assert plan["blockers"] and not calls and not service.reports()
    assert "ENV_TEST_KEY" not in json.dumps(plan["issues"])


def test_queued_budget_change_has_saved_reason_and_does_not_dispatch(paused):
    worker, manifest, calls, _, entered, release = paused
    first = submit(worker, manifest)
    assert entered.wait(3)
    second = submit(worker, manifest)
    worker.service.inference.budgets.set_state(
        "workflow", BudgetState(enabled=False, reason="Local test")
    )
    release.set()
    finished(worker.service, first["id"])
    report = finished(worker.service, second["id"])
    assert report["status"] == "blocked" and not report["request_ids"]
    assert report["execution"]["issues"][0]["code"] == "budget_paused"
    assert report["execution"]["issues"][0]["budget"] == "workflow"
    assert len(calls) == 1
    assert worker.service.inference.budgets.get("workflow")["held_usd"] == "0.100000"


def test_queue_capacity_and_duplicate_identity_have_distinct_admission(paused):
    worker, manifest, calls, _, entered, _ = paused
    first = submit(worker, manifest)
    assert entered.wait(3)
    assert worker.status()["accepting"] and worker.status()["available_slots"] == 3
    queued = [submit(worker, manifest) for _ in range(3)]
    status = worker.status()
    assert not status["accepting"] and status["available_slots"] == 0 and status["queued"] == 3
    with pytest.raises(ComparisonAdmission) as rejected:
        submit(worker, manifest)
    assert not rejected.value.existing and rejected.value.issues[0]["code"] == "queue_full"
    plan = worker.service.plan(manifest["id"], choices())
    with pytest.raises(ComparisonAdmission) as existing:
        worker.submit(manifest["id"], choices(), plan["approval_digest"], first["id"], "operator")
    assert existing.value.existing and not existing.value.issues
    worker.stop(queued[0]["id"])
    assert worker.status()["accepting"] and worker.status()["available_slots"] == 1
    assert len(worker.service.reports()) == 4 and not calls


def test_concurrent_same_identity_admits_once_and_identifies_existing_run(paused):
    worker, manifest, _, _, entered, _ = paused
    run_id = str(uuid.uuid4())
    plan = worker.service.plan(manifest["id"], choices())

    def attempt():
        try:
            return worker.submit(
                manifest["id"], choices(), plan["approval_digest"], run_id, "operator"
            )["id"]
        except ComparisonAdmission as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: attempt(), range(2)))
    assert entered.wait(3)
    assert results.count(run_id) == 1
    existing = next(r for r in results if isinstance(r, ComparisonAdmission))
    assert existing.existing and existing.run_id == run_id
    assert len(worker.service.reports()) == 1


def test_api_unavailable_worker_explicitly_rejects_without_creating_a_run(benchmark, settings):
    service, manifest, calls, _ = benchmark
    client = TestClient(create_app(settings), headers={"Authorization": f"Bearer {settings.token}"})
    identifier = str(uuid.uuid4())
    response = client.post(
        f"/v1/environments/{manifest['id']}/runs",
        json=body(service, manifest),
        headers={"Idempotency-Key": identifier},
    )
    assert response.status_code == 409
    admission = response.json()["comparison_admission"]
    assert admission["state"] == "rejected" and admission["run_id"] == identifier
    assert admission["issues"][0]["code"] == "worker_unavailable"
    assert not calls and not service.reports()


def test_failure_after_commit_is_not_reported_as_rejected_and_retry_does_not_dispatch_again(
    benchmark, settings, monkeypatch
):
    service, manifest, calls, _ = benchmark
    original = ComparisonRuns.submit

    def lost_response(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError("private-response-secret-canary")

    monkeypatch.setattr(ComparisonRuns, "submit", lost_response)
    identifier = str(uuid.uuid4())
    path = f"/v1/environments/{manifest['id']}/runs"
    request_body = body(service, manifest)
    with TestClient(
        create_app(settings),
        headers={"Authorization": f"Bearer {settings.token}"},
        raise_server_exceptions=False,
    ) as client:
        response = client.post(path, json=request_body, headers={"Idempotency-Key": identifier})
        assert response.status_code == 500 and "comparison_admission" not in response.text
        assert "private-response-secret-canary" not in response.text
        report = finished(service, identifier)
        assert report["status"] == "completed" and len(calls) == 4
        repeat = client.post(path, json=request_body, headers={"Idempotency-Key": identifier})
        assert repeat.status_code == 409
        assert repeat.json()["comparison_admission"]["state"] == "existing"
        assert len(calls) == 4 and len(service.reports()) == 1


def test_preflight_exception_text_never_reaches_admission_or_saved_reports(benchmark, monkeypatch):
    service, manifest, calls, _ = benchmark
    worker = ComparisonRuns(service)

    def broken(*args, **kwargs):
        raise ValueError("private-path-or-credential-canary")

    monkeypatch.setattr(service, "plan", broken)
    worker.start()
    try:
        with pytest.raises(ComparisonAdmission) as error:
            worker.submit(manifest["id"], choices(), "0" * 64, str(uuid.uuid4()), "operator")
        assert error.value.issues[0]["code"] == "checks_unavailable"
        assert "canary" not in str(error.value) + json.dumps(error.value.issues)
        assert not calls and not service.reports()
    finally:
        worker.close()
