from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from faraday_compute.service import Service
from faraday_compute.store import Conflict


def approved(service, evaluation):
    plan = service.create(evaluation)
    return service.approve(plan["id"], plan["digest"])


def test_apply_requires_exact_approval(service, evaluation, driver):
    plan = service.create(evaluation)
    with pytest.raises(Conflict):
        service.apply(plan["id"])
    with pytest.raises(Conflict):
        service.approve(plan["id"], "0" * 64)
    assert driver.applies == 0


def test_submission_is_not_readiness_and_retries_do_not_replay(service, evaluation, driver):
    plan = approved(service, evaluation)
    assert service.apply(plan["id"])["status"] == "submitted"
    assert service.apply(plan["id"])["status"] == "submitted"
    assert driver.applies == 1
    assert service.observe(plan["id"])["phase"] == "pending"
    assert [e["action"] for e in service.store.events(plan["id"])] == [
        "planned",
        "approved",
        "applying",
        "submitted",
    ]


def test_concurrent_apply_only_executes_once(service, evaluation, driver):
    plan = approved(service, evaluation)

    def apply_once():
        try:
            service.apply(plan["id"])
        except Conflict:
            pass

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _: apply_once(), range(12)))
    assert driver.applies == 1


def test_partial_failure_does_not_replay(service, evaluation, driver):
    plan = approved(service, evaluation)
    driver.fail_apply = True
    with pytest.raises(RuntimeError):
        service.apply(plan["id"])
    with pytest.raises(Conflict):
        service.apply(plan["id"])
    assert driver.applies == 1
    assert service.get(plan["id"])["status"] == "failed"


def test_preflight_failure_preserves_approval(service, evaluation, driver, monkeypatch):
    plan = approved(service, evaluation)

    def fail(_):
        raise RuntimeError("runtime missing")

    monkeypatch.setattr(driver, "preflight", fail)
    with pytest.raises(RuntimeError):
        service.apply(plan["id"])
    assert service.get(plan["id"])["status"] == "approved"
    assert driver.applies == 0


def test_state_survives_restart_and_context_change_is_rejected(
    service, settings, evaluation, driver
):
    plan = approved(service, evaluation)
    restarted = Service(settings, driver)
    assert restarted.get(plan["id"])["status"] == "approved"
    wrong_cluster = Service(replace(settings, context="another-customer"), driver)
    with pytest.raises(Conflict, match="context changed"):
        wrong_cluster.apply(plan["id"])
    assert driver.applies == 0


def test_tenant_scope_is_enforced(service, settings, evaluation, driver):
    plan = service.create(evaluation)
    other = Service(replace(settings, tenant="other"), driver)
    assert other.list() == []
    with pytest.raises(KeyError):
        other.get(plan["id"])
    with pytest.raises(Conflict):
        other.create(evaluation)


def test_plan_digest_detects_tampering(service, evaluation):
    plan = service.create(evaluation)
    plan["manifests"][-1]["spec"]["backoffLimit"] = 99
    with pytest.raises(Conflict, match="integrity"):
        service._verify(plan)


def test_deletion_distinguishes_request_from_observation(service, evaluation, driver):
    plan = approved(service, evaluation)
    service.apply(plan["id"])
    assert service.delete(plan["id"])["status"] == "deletion_requested"
    service.delete(plan["id"])
    assert driver.deletes == 1
    assert service.observe(plan["id"])["phase"] == "deleted"


def test_new_runs_get_distinct_namespaces(service, evaluation):
    first, second = service.create(evaluation), service.create(evaluation)
    assert first["namespace"] != second["namespace"]
    assert len(first["namespace"]) <= 63
