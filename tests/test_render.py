import pytest
from kubernetes_validate import validate
from pydantic import ValidationError

from faraday_compute.models import spec_adapter
from faraday_compute.render import render


@pytest.mark.parametrize("fixture_name", ["evaluation", "model", "training"])
def test_kubernetes_schema(request, fixture_name):
    spec = request.getfixturevalue(fixture_name)
    for resource in render(spec, "a" * 32):
        validate(resource, desired_version="1.31.0", strict=True)


def test_evaluation_is_bounded_and_isolated(evaluation):
    docs = render(evaluation, "b" * 32)
    job = next(d for d in docs if d["kind"] == "Job")
    pod = job["spec"]["template"]["spec"]
    assert "runtimeClassName" not in pod
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True
    assert job["spec"]["activeDeadlineSeconds"] == 3600
    assert job["spec"]["backoffLimit"] == 0
    assert job["spec"]["ttlSecondsAfterFinished"] == 86400
    policies = [d for d in docs if d["kind"] == "NetworkPolicy"]
    assert len(policies) == 2
    assert policies[0]["spec"]["ingress"] == []
    assert policies[0]["spec"]["egress"] == []
    assert pod["containers"][0]["resources"]["limits"]["ephemeral-storage"] == "256Mi"
    egress = policies[1]["spec"]["egress"]
    assert (
        egress[0]["to"][0]["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
        == evaluation.target_namespace
    )
    assert pod["containers"][0]["command"] == ["python", "/runner/evaluator.py"]


def test_model_uses_local_weights_and_internal_authenticated_endpoint(model):
    docs = render(model, "c" * 32)
    pod = next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"]
    container = pod["containers"][0]
    env = {e["name"]: e for e in container["env"]}
    assert env["HF_HUB_OFFLINE"]["value"] == "1"
    assert env["VLLM_API_KEY"]["valueFrom"]["secretKeyRef"]["key"] == "api-key"
    assert container["resources"]["limits"]["nvidia.com/gpu"] == "1"
    assert "--trust-remote-code" not in container["args"]
    assert (
        next(v for v in pod["volumes"] if v["name"] == "weights")["persistentVolumeClaim"][
            "readOnly"
        ]
        is True
    )
    assert next(d for d in docs if d["kind"] == "Service")["spec"]["type"] == "ClusterIP"
    allow = next(d for d in docs if d["metadata"]["name"] == "inference-clients")
    peer = allow["spec"]["ingress"][0]["from"][0]
    assert "namespaceSelector" in peer and "podSelector" in peer
    assert "egress" not in allow["spec"]


@pytest.mark.parametrize(
    "changes",
    [
        {"image": "python:latest"},
        {"privileged": True},
        {"runtime_class": "runc"},
        {"timeout_seconds": 0},
        {"timeout_seconds": 86401},
        {"command": []},
        {"command": ["a" * 17000]},
        {"name": "../../escape"},
        {"tenant": "kube-system/../demo"},
        {"resources": {"cpu_millis": 999999}},
        {"dataset_path": "/datasets/../../etc"},
        {"min_score": float("nan")},
    ],
)
def test_invalid_or_unsafe_specs_are_rejected(evaluation, changes):
    with pytest.raises(ValidationError):
        spec_adapter.validate_python({**evaluation.model_dump(), **changes})


def test_model_cannot_escape_weights_mount(model):
    with pytest.raises(ValidationError):
        spec_adapter.validate_python({**model.model_dump(), "model_path": "/models/../../etc"})


def test_native_serving_parser_is_explicit_bounded_and_does_not_change_network(model):
    spec = spec_adapter.validate_python({**model.model_dump(), "tool_call_parser": "hermes"})
    docs = render(spec, "e" * 32)
    pod = next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"]
    assert pod["containers"][0]["args"][-3:] == [
        "--enable-auto-tool-choice",
        "--tool-call-parser",
        "hermes",
    ]
    assert next(d for d in docs if d["kind"] == "Service")["spec"]["type"] == "ClusterIP"
    assert pod["automountServiceAccountToken"] is False
    for resource in docs:
        validate(resource, desired_version="1.31.0", strict=True)
    with pytest.raises(ValidationError):
        spec_adapter.validate_python({**model.model_dump(), "tool_call_parser": "custom-plugin"})


def test_training_cannot_access_network_and_preserves_inputs(training):
    docs = render(training, "d" * 32)
    job = next(d for d in docs if d["kind"] == "Job")
    pod = job["spec"]["template"]["spec"]
    assert pod["containers"][0]["resources"]["limits"]["nvidia.com/gpu"] == "1"
    mounts = {v["name"]: v for v in pod["containers"][0]["volumeMounts"]}
    assert mounts["weights"]["readOnly"] and mounts["dataset"]["readOnly"]
    assert mounts["output"]["readOnly"] is False
    policies = [d for d in docs if d["kind"] == "NetworkPolicy"]
    assert len(policies) == 1 and policies[0]["spec"]["egress"] == []
