import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from kubernetes_validate import validate
from test_managed_runs import profile
from test_managed_sagemaker import ACCOUNT, REGISTRY

from faraday_compute.managed_models import ManagedProfile
from faraday_compute.operator_drain import TERMINATION_GRACE_SECONDS

spec = importlib.util.spec_from_file_location("aws_eks", Path("scripts/aws_eks.py"))
eks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eks)


@pytest.fixture
def release(settings):
    body = profile(settings).model_dump(mode="json")
    body["compute"].update(
        backend="aws-sagemaker",
        gpu_count=1,
        worker_image=REGISTRY + "a" * 64,
        full_hourly_usd="1.515",
        worker_arch="amd64",
        shared_root="/artifacts",
        aws={
            "region": "us-east-1",
            "account_id": ACCOUNT,
            "workload_role_arn": f"arn:aws:iam::{ACCOUNT}:role/workload",
            "execution_role_arn": f"arn:aws:iam::{ACCOUNT}:role/execution",
            "cleanup_role_arn": f"arn:aws:iam::{ACCOUNT}:role/cleanup",
            "bucket": "managed-private-test",
            "prefix": "fc-managed",
            "serving_image": REGISTRY + "b" * 64,
            "instance_types": ["ml.g5.xlarge"],
        },
    )
    plan = eks.Install(
        cluster="existing",
        namespace="studio",
        service_account="operator",
        access_secret="studio-signin",
        data_claim="journal",
        artifacts_claim="artifacts",
        operator_image=REGISTRY + "d" * 64,
        serving_digest="sha256:" + "e" * 64,
        https_cidrs=["10.0.1.0/24"],
        database_cidrs=["10.0.2.0/24"],
    )
    rates = eks.SageMakerRates(
        region="us-east-1",
        reviewed_on="2026-12-12",
        training={"ml.g5.xlarge": "1.515"},
        serving={"ml.g5.xlarge": "1.410"},
    )
    return plan, ManagedProfile.model_validate(body), rates


def test_private_native_operator(release):
    policy, config, service, deployment = eks.manifests(*release)
    for resource in (policy, config, service, deployment):
        validate(resource, "1.31", strict=True)
    assert service["spec"]["type"] == "ClusterIP"
    assert config["immutable"]
    assert ManagedProfile.model_validate_json(config["data"]["profile.json"]) == release[1]
    assert policy["spec"]["podSelector"] == deployment["spec"]["selector"]
    assert policy["spec"]["ingress"][0]["from"] == [
        {"podSelector": {"matchLabels": {"faraday.compute/gateway": "faraday-aws"}}}
    ]
    assert deployment["spec"]["strategy"] == {"type": "Recreate"}
    assert deployment["spec"]["replicas"] == 1
    spec = deployment["spec"]["template"]["spec"]
    assert spec["serviceAccountName"] == "operator" and not spec["automountServiceAccountToken"]
    container = spec["containers"][0]
    assert container["securityContext"]["readOnlyRootFilesystem"]
    env = {item["name"]: item for item in container["env"]}
    assert env["FARADAY_APPLY_ENABLED"]["value"] == "true"
    assert env["FARADAY_API_TOKEN"]["valueFrom"]["secretKeyRef"]["name"] == "studio-signin"
    assert env["FARADAY_DATABASE_URL"]["valueFrom"]["secretKeyRef"] == {
        "name": "studio-signin",
        "key": "FARADAY_DATABASE_URL",
    }
    assert policy["spec"]["egress"][-1] == {
        "to": [{"ipBlock": {"cidr": "10.0.2.0/24"}}],
        "ports": [{"protocol": "TCP", "port": 5432}],
    }
    assert "AWS_ACCESS_KEY_ID" not in env and "envFrom" not in container


def test_health_and_shutdown_contract(release):
    deployment = eks.manifests(*release)[-1]
    spec = deployment["spec"]["template"]["spec"]
    assert spec["terminationGracePeriodSeconds"] == TERMINATION_GRACE_SECONDS
    (container,) = spec["containers"]
    assert container["lifecycle"]["preStop"]["exec"]["command"] == [
        "python",
        "-m",
        "faraday_compute.operator_drain",
    ]
    probe = ["python", "-m", "faraday_compute.health_probe"]
    for name, args in [("readinessProbe", []), ("livenessProbe", ["--live"])]:
        assert container[name]["exec"]["command"] == probe + args
        assert container[name]["timeoutSeconds"] == 5
    assert container["startupProbe"]["exec"]["command"] == probe


def test_operator_egress_is_limited_to_explicit_destinations(release):
    policy = eks.manifests(*release)[0]["spec"]
    assert set(policy["policyTypes"]) == {"Ingress", "Egress"}
    dns, identity, https, database = policy["egress"]
    assert dns["to"] == [
        {
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
        }
    ]
    assert sorted((p["protocol"], p["port"]) for p in dns["ports"]) == [("TCP", 53), ("UDP", 53)]
    for rule, cidr, port in [
        (identity, "169.254.170.23/32", 80),
        (https, "10.0.1.0/24", 443),
        (database, "10.0.2.0/24", 5432),
    ]:
        assert rule == {
            "to": [{"ipBlock": {"cidr": cidr}}],
            "ports": [{"protocol": "TCP", "port": port}],
        }


@pytest.mark.parametrize(
    "changes",
    [
        {"operator_image": "other.example/operator:latest"},
        {"operator_image": REGISTRY.replace(ACCOUNT, "111111111111") + "f" * 64},
        {"https_cidrs": ["0.0.0.0/0"]},
        {"https_cidrs": ["169.254.169.254/32"]},
        {"database_cidrs": ["0.0.0.0/0"]},
        {"database_cidrs": []},
        {"database_cidrs": ["169.254.169.254/32"]},
        {"data_claim": "artifacts"},
        {"namespace": "../elsewhere"},
    ],
)
def test_bad_install_rejected(release, changes):
    plan, managed, rates = release
    with pytest.raises(ValueError):
        eks.manifests(eks.Install(**{**plan.model_dump(), **changes}), managed, rates)


def test_aws_identity_and_no_default_cluster(release):
    plan, managed, _ = release
    aws = managed.compute.aws
    identity = {"Account": ACCOUNT, "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/admin/session"}
    cluster = {
        "name": plan.cluster,
        "arn": f"arn:aws:eks:us-east-1:{ACCOUNT}:cluster/existing",
        "status": "ACTIVE",
        "endpoint": "https://cluster.invalid",
        "certificateAuthority": {"data": "ca"},
    }
    assoc = {
        "roleArn": aws.workload_role_arn,
        "namespace": "studio",
        "serviceAccount": "operator",
        "associationId": "a",
    }
    client = SimpleNamespace(
        get_caller_identity=lambda: identity,
        describe_cluster=lambda **kw: {"cluster": cluster},
        list_pod_identity_associations=lambda **kw: {"associations": [assoc]},
        describe_pod_identity_association=lambda **kw: {"association": assoc},
        describe_images=lambda **kw: {"imageDetails": kw["imageIds"]},
    )

    def check():
        return eks.verify_cloud(lambda service: client, plan, aws, [plan.operator_image])

    assert check() == (cluster, "a")
    connection = eks.kubeconfig(cluster, "us-east-1", "reviewed")
    assert connection["users"][0]["user"]["exec"]["args"][:4] == [
        "--profile",
        "reviewed",
        "--region",
        "us-east-1",
    ]
    assoc["roleArn"] = "other"
    with pytest.raises(ValueError, match="role"):
        check()
    identity["Arn"] = f"arn:aws:iam::{ACCOUNT}:root"
    with pytest.raises(ValueError, match="account"):
        check()


def test_review_then_create_without_overwriting_live_state(release):
    plan, _, _ = release
    docs = eks.manifests(*release)
    written, workloads = [], []
    disks = [
        dict(
            VolumeId=f"vol-{i}",
            Encrypted=True,
            AvailabilityZone="az",
            Attachments=[],
            State="available",
        )
        for i in [1, 2]
    ]
    ec2 = SimpleNamespace(describe_volumes=lambda **kw: {"Volumes": disks})

    def kube(action, kind, *args, body=None):
        if action == "create":
            if kind == "-f":
                written.append(body["kind"])
            else:
                assert kind == "--dry-run=server"
            return body
        if kind == "serviceaccount":
            return {"metadata": {"uid": "operator"}}
        if kind == "pvc":
            return {
                "status": {"phase": "Bound"},
                "metadata": {"uid": args[0]},
                "spec": {"volumeName": args[0], "accessModes": ["ReadWriteOnce"]},
            }
        if kind == "pv":
            return {
                "metadata": {},
                "spec": {
                    "claimRef": {"uid": args[0]},
                    "csi": {
                        "driver": "ebs.csi.aws.com",
                        "volumeHandle": "vol-1" if args[0] == "journal" else "vol-2",
                    },
                },
            }
        return {"items": workloads}

    def run(approve=None):
        return eks.deploy(
            plan,
            docs,
            lambda service: ec2,
            kube,
            {"arn": "cluster", "certificateAuthority": {"data": "ca"}},
            "a",
            approve,
        )

    sha = run()["install_sha256"]
    assert not written
    with pytest.raises(ValueError, match="changed"):
        run("other")
    disks[0]["Encrypted"] = False
    with pytest.raises(ValueError, match="encrypted"):
        run(sha)
    disks[0]["Encrypted"] = True
    workloads.append(
        {"kind": "Pod", "spec": {"volumes": [{"persistentVolumeClaim": {"claimName": "journal"}}]}}
    )
    with pytest.raises(ValueError, match="references"):
        run(sha)
    assert not written
    workloads.clear()
    assert run(sha)["status"] == "created"
    assert written == ["NetworkPolicy", "ConfigMap", "Service", "Deployment"]


def test_status_requires_the_reviewed_private_release(release):
    plan, _, _ = release
    docs = eks.manifests(*release)
    policy, config, service, deployment = copy.deepcopy(docs)
    deployment["metadata"]["generation"] = 3
    deployment["status"] = dict(
        observedGeneration=3, replicas=1, readyReplicas=1, updatedReplicas=1, availableReplicas=1
    )
    pod = {
        "metadata": {"name": "operator-1"},
        "spec": deployment["spec"]["template"]["spec"],
        "status": {"containerStatuses": [{"ready": True, "imageID": plan.operator_image}]},
    }
    objects = {
        "pods": {"items": [pod]},
        "deployment": deployment,
        "service": service,
        "configmap": config,
        "networkpolicy": policy,
    }

    def kube(action, kind, *args):
        assert action == "get"
        return objects[kind]

    assert eks.status(plan, docs, kube)["status"] == "ready"
    service["spec"]["externalIPs"] = ["192.0.2.4"]
    with pytest.raises(ValueError, match="private service"):
        eks.status(plan, docs, kube)
    del service["spec"]["externalIPs"]
    pod["status"]["containerStatuses"][0]["imageID"] = REGISTRY + "1" * 64
    with pytest.raises(ValueError, match="live operator"):
        eks.status(plan, docs, kube)
    deployment["status"]["observedGeneration"] = 2
    with pytest.raises(ValueError, match="ready replica"):
        eks.status(plan, docs, kube)
