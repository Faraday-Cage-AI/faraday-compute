"""AWS setup contracts and read-only readiness, without paid resources or credentials."""

import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from kubernetes_validate import validate
from test_managed_kube import setup as kube_setup
from typer.testing import CliRunner

from faraday_compute.cli import app
from faraday_compute.kubernetes import ClusterError
from faraday_compute.managed_readiness import check_managed_aws
from faraday_compute.managed_setup import ManagedAWSSetup, prepare_managed_aws
from faraday_compute.render import POOL


def configuration(settings):
    backend, _, _ = kube_setup(settings)
    profile = backend.profile.model_copy(
        update={
            "compute": backend.compute.model_copy(
                update={
                    "shared_root": Path("/artifacts"),
                    "training_pool": "managed-gpu",
                    "inference_pool": "managed-gpu",
                }
            )
        }
    )
    setup = ManagedAWSSetup(
        aws_account_id="999999999999",
        aws_region="us-east-1",
        efs_filesystem_id="fs-0123456789abcdef0",
        efs_access_point_id="fsap-0123456789abcdef0",
        operator_claim=profile.compute.volume_claim,
        operator_container="web",
        service_account="faraday-managed",
        api_server_cidrs=["10.0.0.1/32", "10.0.1.2/32"],
        approval_ref="Synthetic setup fixture, never apply",
    )
    return profile, setup


def test_bundle_keeps_claims_namespaced_identity_scoped_and_compute_disabled(settings):
    profile, setup = configuration(settings)
    bundle = prepare_managed_aws(profile, setup)
    assert not bundle["cluster_changed"] and not bundle["workload_started"]
    assert not bundle["cloud_run_qualified"]
    assert prepare_managed_aws(profile, setup) == bundle
    for resource in bundle["resources"]:
        validate(resource, "1.35.0", strict=True)
        assert resource["kind"] not in {"Job", "Deployment", "Secret", "Node", "StorageClass"}
    volumes = [r for r in bundle["resources"] if r["kind"] == "PersistentVolume"]
    assert len(volumes) == 2
    assert len({v["spec"]["csi"]["volumeHandle"] for v in volumes}) == 1
    assert len({v["spec"]["claimRef"]["namespace"] for v in volumes}) == 2
    assert all(v["spec"]["persistentVolumeReclaimPolicy"] == "Retain" for v in volumes)
    assert all(v["spec"]["mountOptions"] == ["tls"] for v in volumes)
    cluster_role = next(r for r in bundle["resources"] if r["kind"] == "ClusterRole")
    assert all(r["verbs"] == ["get"] and r["resourceNames"] for r in cluster_role["rules"])
    operator_role = next(
        r
        for r in bundle["resources"]
        if r["kind"] == "Role"
        and r["metadata"]["namespace"] == profile.compute.controller_namespace
    )
    assert operator_role["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["persistentvolumeclaims"],
            "resourceNames": [setup.operator_claim],
            "verbs": ["get"],
        }
    ]
    assert all("*" not in json.dumps(r) for r in bundle["resources"] if "Role" in r["kind"])
    assert not any(
        r["kind"] == "Namespace" and r["metadata"]["name"] == "operator"
        for r in bundle["resources"]
    )
    namespace = next(r for r in bundle["resources"] if r["kind"] == "Namespace")
    assert namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    quota = next(r for r in bundle["resources"] if r["kind"] == "ResourceQuota")
    assert quota["spec"]["hard"]["requests.nvidia.com/gpu"] == "1"
    patch = bundle["operator_deployment_patch"]["spec"]["template"]["spec"]
    assert patch["automountServiceAccountToken"] is False
    assert patch["serviceAccountName"] == setup.service_account
    env = patch["containers"][0]["env"]
    assert {e["name"] for e in env} == {"KUBECONFIG", "FARADAY_KUBE_CONTEXT"}
    assert not any("token" in e["name"].lower() for e in env)
    config = next(r for r in bundle["resources"] if r["kind"] == "ConfigMap")
    kubeconfig = yaml.safe_load(config["data"]["kubeconfig"])
    assert kubeconfig["users"][0]["user"] == {
        "tokenFile": "/var/run/secrets/faraday-managed/token",
    }
    identity = next(v for v in patch["volumes"] if v["name"] == "managed-identity")
    assert identity["projected"]["sources"][0]["serviceAccountToken"]["expirationSeconds"] == 3600


@pytest.mark.parametrize(
    "cidrs",
    [
        ["0.0.0.0/0"],
        ["10.0.0.0/8"],
        ["127.0.0.1/32"],
        ["8.8.8.8/32"],
        ["::/0"],
        ["10.0.0.1/32"] * 2,
    ],
)
def test_no_broad_api_egress(settings, cidrs):
    _, setup = configuration(settings)
    with pytest.raises(ValueError):
        ManagedAWSSetup.model_validate({**setup.model_dump(), "api_server_cidrs": cidrs})


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "default"},
        {"namespace": "kube-system"},
        {"namespace": "operator"},
        {"shared_root": Path("/data/models")},
        {"shared_root": Path("/")},
    ],
)
def test_prepare_refuses_shared_namespaces_or_operator_state_mounts(settings, change):
    profile, setup = configuration(settings)
    profile = profile.model_copy(update={"compute": profile.compute.model_copy(update=change)})
    with pytest.raises(ValueError):
        prepare_managed_aws(profile, setup)


@pytest.mark.parametrize("role", ["training", "candidate"])
def test_training_and_inference_can_reuse_one_tainted_pool(settings, role):
    backend, _, run = kube_setup(settings)
    backend.compute = backend.compute.model_copy(
        update={
            "training_pool": "managed-gpu",
            "inference_pool": "managed-gpu",
        }
    )
    job = backend.resources(run, role, {}, 60, token="x" * 48)[-1]
    validate(job, "1.35.0", strict=True)
    pod = job["spec"]["template"]["spec"]
    assert pod["nodeSelector"] == {
        POOL: "managed-gpu",
        "kubernetes.io/os": "linux",
        "kubernetes.io/arch": "amd64",
    }
    assert pod["tolerations"] == [
        {"key": POOL, "operator": "Equal", "value": "managed-gpu", "effect": "NoSchedule"}
    ]


class Reader:
    def __init__(self, profile, setup):
        self.calls, self.denied = [], None
        self.versions = {
            "clientVersion": {"gitVersion": "v1.35.9"},
            "serverVersion": {"gitVersion": "v1.35.9-eks-example"},
        }
        self.resources = copy.deepcopy(prepare_managed_aws(profile, setup)["resources"])
        for r in self.resources:
            if r["kind"] in {"PersistentVolume", "PersistentVolumeClaim"}:
                r["status"] = {"phase": "Bound"}
                r["metadata"]["uid"] = "claim-uid"
            if r["kind"] == "PersistentVolume":
                r["spec"]["claimRef"]["uid"] = "claim-uid"
        self.nodes = []

    def run(self, *args, stdin=None):
        self.calls.append(args)
        assert stdin is None and args[0] in {"get", "auth", "version"}
        if args[0] == "version":
            return json.dumps(self.versions)
        if args[0] == "auth":
            if self.denied and self.denied in args:
                raise ClusterError("SECRET-STDERR-MUST-NOT-LEAK")
            return ""
        if args[1] == "nodes":
            return json.dumps({"items": self.nodes})
        if args[1] == "csidriver":
            return json.dumps({"metadata": {"name": "efs.csi.aws.com"}})
        kind = {"pvc": "PersistentVolumeClaim", "pv": "PersistentVolume", "namespace": "Namespace"}[
            args[1]
        ]
        ns = args[args.index("-n") + 1] if "-n" in args else None
        return json.dumps(
            next(
                r
                for r in self.resources
                if r["kind"] == kind
                and r["metadata"]["name"] == args[2]
                and r["metadata"].get("namespace") == ns
            )
        )


def diagnostic(settings, monkeypatch):
    profile, setup = configuration(settings)
    settings = replace(
        settings, context=profile.compute.context, apply_enabled=True, network_policy_verified=True
    )
    reader = Reader(profile, setup)
    monkeypatch.setattr(
        "faraday_compute.managed_readiness.plain_path",
        lambda path: settings.data_dir.parent / "artifacts",
    )
    monkeypatch.setattr(Path, "is_mount", lambda path: True)
    monkeypatch.setattr(Path, "is_dir", lambda path: True)
    monkeypatch.setattr("faraday_compute.managed_readiness.os.access", lambda *args: True)
    return settings, profile, setup, reader


def test_doctor_is_read_only_does_not_treat_scale_zero_as_failure_or_qualify_cloud(
    settings, monkeypatch
):
    settings, profile, setup, reader = diagnostic(settings, monkeypatch)
    report = check_managed_aws(settings, profile, setup, driver=reader)
    checks = {c["name"]: c for c in report["checks"]}
    assert not report["blocked"]
    assert not report["cloud_run_qualified"] and not report["checks_passed"]
    assert checks["worker_storage"]["status"] == checks["operator_storage"]["status"] == "observed"
    assert checks["gpu_pools"]["status"] == "unverified"
    assert checks["model_files"]["status"] == "unverified"
    assert reader.calls and all(c[0] in {"get", "auth", "version"} for c in reader.calls)


@pytest.mark.parametrize(
    "mutation,blocked",
    [
        ("foreign_namespace", "worker_namespace"),
        ("foreign_volume", "operator_storage"),
        ("client_skew", "kubernetes_client"),
        ("permissions", "worker_permissions"),
    ],
)
def test_doctor_exposes_specific_blockers_without_credentials(
    settings, monkeypatch, mutation, blocked
):
    settings, profile, setup, reader = diagnostic(settings, monkeypatch)
    if mutation == "foreign_namespace":
        reader.resources[0]["metadata"]["labels"]["faraday.compute/tenant"] = "another-tenant"
    elif mutation == "foreign_volume":
        pv = [r for r in reader.resources if r["kind"] == "PersistentVolume"][-1]
        pv["spec"]["csi"]["volumeHandle"] = "fs-other::fsap-other"
    elif mutation == "client_skew":
        reader.versions["clientVersion"]["gitVersion"] = "v1.32.2"
    else:
        reader.denied = "secrets"
    report = check_managed_aws(settings, profile, setup, driver=reader)
    assert report["blocked"]
    assert next(c for c in report["checks"] if c["name"] == blocked)["status"] == "blocked"
    assert "SECRET-STDERR" not in json.dumps(report)


def test_context_mismatch_does_not_touch_a_cluster(settings):
    profile, setup = configuration(settings)
    reader = Reader(profile, setup)
    report = check_managed_aws(
        replace(settings, context="another-cluster"), profile, setup, driver=reader
    )
    assert report["blocked"] and not reader.calls


def test_doctor_accepts_api_storage_defaults_but_not_a_different_class(settings, monkeypatch):
    settings, profile, setup, reader = diagnostic(settings, monkeypatch)
    setup = setup.model_copy(update={"storage_gib": 1024})
    reader = Reader(profile, setup)
    for resource in reader.resources:
        if resource["kind"] == "PersistentVolume":
            resource["spec"].pop("storageClassName")
            resource["spec"]["capacity"]["storage"] = "1Ti"
        if resource["kind"] == "PersistentVolumeClaim":
            resource["spec"]["resources"]["requests"]["storage"] = "1Ti"
    assert not check_managed_aws(settings, profile, setup, driver=reader)["blocked"]
    next(r for r in reader.resources if r["kind"] == "PersistentVolume")["spec"][
        "storageClassName"
    ] = "unreviewed-class"
    assert check_managed_aws(settings, profile, setup, driver=reader)["blocked"]


def test_controller_refuses_unmounted_local_artifacts_before_any_cluster_operation(settings):
    backend, driver, _ = kube_setup(settings)
    backend.settings = replace(backend.settings, context=backend.compute.context)
    with pytest.raises(ClusterError, match="Mount writable shared artifacts"):
        backend.preflight()
    assert not driver.objects and driver.creates == 0


def test_cli_writes_a_reviewable_bundle_without_overwriting_or_applying(settings, tmp_path):
    profile, setup = configuration(settings)
    profile_path, setup_path = tmp_path / "profile.json", tmp_path / "setup.json"
    profile_path.write_text(profile.model_dump_json())
    setup_path.write_text(setup.model_dump_json())
    folder = tmp_path / "review"
    args = ["managed", "prepare", str(profile_path), str(setup_path), "--output-dir", str(folder)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["cluster_changed"] is False
    assert {p.name for p in folder.iterdir()} == {
        "resources.yaml",
        "operator-patch.json",
        "review.json",
    }
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in folder.iterdir())
    assert CliRunner().invoke(app, args).exit_code == 1
