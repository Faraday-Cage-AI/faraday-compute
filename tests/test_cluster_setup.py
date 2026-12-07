import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from kubernetes_validate import validate

from faraday_compute.api import create_app
from faraday_compute.cluster import ClusterProfile, ClusterSetup, check_cluster
from faraday_compute.kubernetes import ClusterError
from faraday_compute.models import TrainingSpec
from faraday_compute.render import POOL
from faraday_compute.store import Conflict


def test_profile_and_preparation_are_private_and_do_not_start_workloads(
    settings, service, training
):
    setup = ClusterSetup(settings)
    profile = setup.save(
        ClusterProfile(
            name="private-gpu", storage_class="encrypted-immediate", training_image=training.image
        )
    )
    assert (
        setup.save(
            ClusterProfile(
                name="private-gpu",
                storage_class="encrypted-immediate",
                training_image=training.image,
            )
        )
        == profile
    )
    plan = service.create(training)
    bundle = setup.prepare(plan, profile["id"])
    assert bundle["cluster_changed"] is False and bundle["workload_started"] is False
    assert not {"Job", "Deployment", "Service", "Secret", "ClusterRoleBinding"} & {
        r["kind"] for r in bundle["resources"]
    }
    pvcs = [r for r in bundle["resources"] if r["kind"] == "PersistentVolumeClaim"]
    assert len(pvcs) == 3
    assert all(p["spec"]["storageClassName"] == "encrypted-immediate" for p in pvcs)
    for resource in bundle["resources"]:
        validate(resource, desired_version="1.31.0", strict=True)
    with pytest.raises(KeyError):
        ClusterSetup(replace(settings, tenant="another")).get(profile["id"])
    with pytest.raises(Conflict, match="context changed"):
        ClusterSetup(replace(settings, context="another")).prepare(plan, profile["id"])


def test_grpo_preparation_includes_readonly_reward_volume(settings, service, training):
    spec = TrainingSpec.model_validate(
        {
            **training.model_dump(),
            "method": "grpo",
            "reward_model_pvc": "rewards",
            "reward_model_path": "/rewards/model",
            "reward_model_sha256": "a" * 64,
        }
    )
    plan = service.create(spec)
    job = next(r for r in plan["manifests"] if r["kind"] == "Job")
    pod = job["spec"]["template"]["spec"]
    assert next(v for v in pod["volumes"] if v["name"] == "reward")["persistentVolumeClaim"][
        "readOnly"
    ]
    assert any(
        v["mountPath"] == "/rewards" and v["readOnly"] for v in pod["containers"][0]["volumeMounts"]
    )
    for resource in plan["manifests"]:
        validate(resource, desired_version="1.31.0", strict=True)
    setup = ClusterSetup(settings)
    profile = setup.save(ClusterProfile(name="private", storage_class="encrypted"))
    assert (
        len(
            [
                r
                for r in setup.prepare(plan, profile["id"])["resources"]
                if r["kind"] == "PersistentVolumeClaim"
            ]
        )
        == 4
    )


def test_preparation_rejects_shared_input_output_volumes(settings, service, training):
    setup = ClusterSetup(settings)
    profile = setup.save(ClusterProfile(name="private", storage_class="encrypted"))
    plan = service.create(training.model_copy(update={"output_pvc": training.base_model_pvc}))
    with pytest.raises(ValueError, match="separate"):
        setup.prepare(plan, profile["id"])


def test_cluster_check_is_read_only_and_never_claims_vpc_qualification(settings):
    class Reader:
        def __init__(self):
            self.calls = []

        def run(self, *args):
            self.calls.append(args)
            assert args[0] == "get"
            if args[1] == "nodes":
                return json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {"labels": {POOL: pool}},
                                "status": {
                                    "conditions": [{"type": "Ready", "status": "True"}],
                                    "allocatable": {"nvidia.com/gpu": "1"},
                                },
                            }
                            for pool in ("training", "inference", "evaluation")
                        ]
                    }
                )
            return '{"items":[{"metadata":{"name":"encrypted"},"volumeBindingMode":"Immediate"}]}'

    reader = Reader()
    report = check_cluster(settings, reader)
    assert len(reader.calls) == 2
    assert all(c["status"] == "observed" for c in report["checks"][:-1])
    assert report["private_deployment_qualified"] is False and report["cluster_changed"] is False
    assert check_cluster(replace(settings, context=""), reader)["checks"][0]["status"] == "missing"
    assert len(reader.calls) == 2


def test_cluster_permission_failure_is_actionable_and_does_not_leak_output(settings):
    class Denied:
        def run(self, *args):
            raise ClusterError("credential material must not be returned")

    report = check_cluster(settings, Denied())
    assert "credential material" not in json.dumps(report)
    assert report["checks"][0]["status"] == "unavailable"


def test_cluster_api_requires_auth_and_explicit_context(settings):
    with TestClient(create_app(replace(settings, context=""))) as client:
        assert client.get("/v1/cluster/check").status_code == 401
        client.headers["Authorization"] = f"Bearer {settings.token}"
        assert (
            client.post(
                "/v1/cluster/profiles", json={"name": "private", "storage_class": "encrypted"}
            ).status_code
            == 422
        )
        assert client.get("/v1/cluster/check").json()["private_deployment_qualified"] is False
