import json
import subprocess
from dataclasses import replace

import pytest

from faraday_compute.kubernetes import ClusterError, Kubernetes
from faraday_compute.render import LABEL


def test_explicit_context_and_no_shell(settings, monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    Kubernetes(settings).run("get", "nodes")
    argv, kwargs = calls[0]
    assert argv[:3] == ["kubectl", "--context", "test-cluster"]
    assert "shell" not in kwargs
    with pytest.raises(ClusterError, match="explicit"):
        Kubernetes(replace(settings, context="")).run("get", "nodes")


def test_network_attestation_required(settings, service, evaluation):
    driver = Kubernetes(replace(settings, apply_enabled=True))
    with pytest.raises(ClusterError, match="network-policy"):
        driver.preflight(service.create(evaluation))


def test_namespace_ownership_required_for_deletion(settings, service, evaluation, monkeypatch):
    driver = Kubernetes(replace(settings, apply_enabled=True))
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        return json.dumps({"metadata": {"labels": {LABEL: "someone-else"}}})

    monkeypatch.setattr(driver, "run", run)
    with pytest.raises(ClusterError, match="not owned"):
        driver.delete(service.create(evaluation))
    assert all(args[0] != "delete" for args in calls)


def test_missing_namespace_deletion_is_idempotent(settings, service, evaluation, monkeypatch):
    driver = Kubernetes(replace(settings, apply_enabled=True))
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        return ""

    monkeypatch.setattr(driver, "run", run)
    driver.delete(service.create(evaluation))
    assert len(calls) == 1


def test_missing_prepared_namespace_blocks_evaluation(settings, service, evaluation, monkeypatch):
    driver = Kubernetes(replace(settings, apply_enabled=True, network_policy_verified=True))

    monkeypatch.setattr(driver, "run", lambda *args: "")
    with pytest.raises(ClusterError, match="foundation"):
        driver.preflight(service.create(evaluation))


def test_stale_deployment_status_is_not_ready(settings, service, model, monkeypatch):
    plan = service.create(model)
    resource = {
        "metadata": {"labels": {LABEL: plan["id"]}, "generation": 2},
        "status": {"observedGeneration": 1, "availableReplicas": 1},
    }
    driver = Kubernetes(settings)
    monkeypatch.setattr(driver, "run", lambda *args: json.dumps(resource))
    assert driver.observe(plan)["phase"] == "pending"
    resource["status"]["observedGeneration"] = 2
    assert driver.observe(plan)["phase"] == "ready"


def test_expired_job_is_absent_not_successful(settings, service, evaluation, monkeypatch):
    driver = Kubernetes(settings)
    monkeypatch.setattr(driver, "run", lambda *args: "")
    assert driver.observe(service.create(evaluation))["phase"] == "absent"
