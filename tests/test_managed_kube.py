"""Kubernetes contracts, idempotent observation and UID-scoped cleanup."""

import copy
import json
from dataclasses import replace
from uuid import uuid4

import pytest
import yaml
from kubernetes_validate import validate
from test_managed_runs import profile

from faraday_compute.kubernetes import ClusterError
from faraday_compute.managed_kube import CONTRACT, ROLE, RUN, ManagedKubernetes
from faraday_compute.source_data import encode, sha


class Driver:
    def __init__(self):
        self.objects = {}
        self.creates = 0
        self.fail_create = False
        self.delete_options = []
        self.pods = []

    def require_writes(self):
        pass

    def run(self, *args, stdin=None):
        if args[:2] == ("get", "pods"):
            return json.dumps({"items": self.pods})
        if args[0] == "get":
            result = self.objects.get((args[1], args[2]))
            return json.dumps(result) if result else ""
        if args[0] == "create":
            self.creates += 1
            document = yaml.safe_load(stdin)
            document["metadata"]["uid"] = uuid4().hex
            self.objects[(document["kind"], document["metadata"]["name"])] = document
            if self.fail_create:
                raise ClusterError("API response lost after committing")
            return document["metadata"]["name"]
        if args[0] == "delete":
            self.delete_options.append(json.loads(stdin))
            assert args[1] == "--raw" and args[-2:] == ("-f", "-")
            return ""
        raise AssertionError(args)


def setup(settings):
    config = profile(settings)
    body = config.model_dump(mode="json")
    body["compute"].update(
        backend="kubernetes",
        context="test-cluster",
        namespace="managed-demo",
        volume_claim="shared-models",
        worker_image="example.test/trainer@sha256:" + "c" * 64,
        controller_namespace="operator",
        controller_selector={"app": "faraday"},
        gpu_count=1,
        full_hourly_usd="2",
        network_policy_verified=True,
    )
    config = type(config).model_validate(body)
    driver = Driver()
    backend = ManagedKubernetes(
        replace(settings, apply_enabled=True, network_policy_verified=True), config, driver
    )
    run = {
        "id": uuid4().hex,
        "tenant": settings.tenant,
        "model": {"sha256": "a" * 64},
        "request": {"reward_model": None},
        "result": {"artifact": {"sha256": "b" * 64}},
    }
    return backend, driver, run


@pytest.mark.parametrize("role", ["training", "candidate"])
def test_private_bounded_manifests_do_not_mount_the_held_out_set(settings, role):
    backend, _, run = setup(settings)
    resources = backend.resources(run, role, {"binding.json": {}}, 60, token="x" * 48)
    for resource in resources:
        assert validate(resource, "1.31.0", strict=True)
    job = resources[-1]
    assert job["kind"] == "Job" and job["spec"]["activeDeadlineSeconds"] == 60
    assert job["spec"]["backoffLimit"] == 0
    pod = job["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["restartPolicy"] == "Never"
    mounts = pod["containers"][0]["volumeMounts"]
    assert all(
        "test" not in json.dumps(m) and m.get("subPath", "") != ""
        for m in mounts
        if m["name"] == "artifacts"
    )
    assert not any(m["mountPath"] == "/inputs" for m in mounts) if role == "candidate" else True
    policy = next(r for r in resources if r["kind"] == "NetworkPolicy")
    assert policy["spec"]["egress"] == []
    if role == "candidate":
        service = next(r for r in resources if r["kind"] == "Service")
        assert service["spec"]["type"] == "ClusterIP"
        origin = policy["spec"]["ingress"][0]["from"][0]
        assert "namespaceSelector" in origin and "podSelector" in origin
    else:
        assert policy["spec"]["ingress"] == []


def test_lost_create_response_is_observed_without_duplicate_dispatch(settings):
    backend, driver, run = setup(settings)
    job = backend.resources(run, "training", {}, 60)[-1]
    driver.fail_create = True
    receipt = backend.ensure(job, allow_create=True)
    assert receipt["uid"] and driver.creates == 1
    assert backend.ensure(job, allow_create=False, uid=receipt["uid"]) == receipt
    assert driver.creates == 1
    driver.objects.clear()
    with pytest.raises(ClusterError, match="absent"):
        backend.ensure(job, allow_create=False, uid=receipt["uid"])
    assert driver.creates == 1


def test_uid_or_spec_changes_block_adoption_and_delete_uses_uid(settings):
    backend, driver, run = setup(settings)
    job = backend.resources(run, "training", {}, 60)[-1]
    receipt = backend.ensure(job, allow_create=True)
    actual = driver.objects[("Job", receipt["name"])]
    actual["spec"]["template"]["spec"]["containers"][0]["image"] = "different"
    with pytest.raises(ClusterError, match="contract"):
        backend.ensure(job, allow_create=False, uid=receipt["uid"])
    actual["metadata"]["uid"] = "replaced"
    with pytest.raises(ClusterError, match="identity"):
        backend.remove(run["id"], "training", receipt)
    actual["metadata"]["uid"] = receipt["uid"]
    assert backend.remove(run["id"], "training", receipt) is False
    assert driver.delete_options == [
        {
            "apiVersion": "v1",
            "kind": "DeleteOptions",
            "propagationPolicy": "Foreground",
            "preconditions": {"uid": receipt["uid"]},
        }
    ]
    driver.objects.clear()
    driver.pods = [
        {
            "metadata": {
                "labels": {RUN: run["id"], ROLE: "training"},
                "ownerReferences": [{"uid": receipt["uid"]}],
            },
            "status": {"phase": "Running"},
        }
    ]
    assert backend.remove(run["id"], "training", receipt) is False
    driver.pods[0]["status"]["phase"] = "Succeeded"
    assert backend.remove(run["id"], "training", receipt) is True


def test_persisted_job_contract_survives_defaulted_quantities(settings):
    backend, driver, run = setup(settings)
    job = backend.resources(run, "training", {}, 60)[-1]
    receipt = backend.ensure(job, allow_create=True)
    actual = driver.objects[("Job", receipt["name"])]
    resources = actual["spec"]["template"]["spec"]["containers"][0]["resources"]
    for key in ("requests", "limits"):
        resources[key]["cpu"] = "4"
        resources[key]["memory"] = "32Gi"
    assert backend.ensure(job, allow_create=False, uid=receipt["uid"]) == receipt
    unsigned = copy.deepcopy(job)
    digest = unsigned["metadata"].pop("annotations")[CONTRACT]
    assert sha(encode(unsigned)) == digest
