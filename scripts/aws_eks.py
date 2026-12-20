"""Install a private Faraday Studio + SageMaker operator directly on Amazon EKS."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from ipaddress import IPv4Network
from pathlib import Path
from typing import Annotated

import botocore.session
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import Field, ValidationError

from faraday_compute.managed_models import ManagedProfile
from faraday_compute.managed_sagemaker_models import SageMakerRates
from faraday_compute.models import StrictModel

NAME = "faraday-aws"
DNSName = Annotated[str, Field(pattern=r"^[a-z]([-a-z0-9]*[a-z0-9])?$", max_length=63)]


class Install(StrictModel):
    cluster: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    namespace: DNSName
    service_account: DNSName
    access_secret: DNSName
    data_claim: DNSName
    artifacts_claim: DNSName
    operator_image: str
    serving_digest: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    https_cidrs: list[IPv4Network] = Field(min_length=1, max_length=4096)
    database_cidrs: list[IPv4Network] = Field(min_length=1, max_length=64)


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def validate(plan, profile, rates):
    compute = profile.compute
    aws = compute.aws
    if compute.backend != "aws-sagemaker" or not aws or str(compute.shared_root) != "/artifacts":
        raise ValueError("Select an AWS SageMaker profile with shared_root /artifacts")
    if plan.data_claim == plan.artifacts_claim:
        raise ValueError("Use different claims for state and artifacts")
    if rates.region != aws.region or any(
        set(table) != set(aws.instance_types) or max(table.values()) > compute.full_hourly_usd
        for table in (rates.training, rates.serving)
    ):
        raise ValueError("Check region, allowed instance types and the hourly ceiling")
    registry = f"{aws.account_id}.dkr.ecr.{aws.region}.amazonaws.com/"
    for image in [plan.operator_image, compute.worker_image, aws.serving_image]:
        if not image.startswith(registry) or not re.fullmatch(
            r"[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}", image[len(registry) :]
        ):
            raise ValueError("Use digests in the workload account and regional ECR registry")
    for network in plan.https_cidrs + plan.database_cidrs:
        if (
            network.prefixlen < 8
            or network.is_multicast
            or any(
                network.overlaps(IPv4Network(block))
                for block in ("0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16")
            )
        ):
            raise ValueError("Use specific approved network ranges without link-local addresses")


def pod_spec(plan, profile, config):
    env = {
        "FARADAY_TENANT": profile.tenant,
        "FARADAY_APPLY_ENABLED": "true",
        "FARADAY_MANAGED_PROFILE": "/etc/faraday/profile.json",
        "FARADAY_SAGEMAKER_RATES": "/etc/faraday/rates.json",
        "FARADAY_SAGEMAKER_SERVING_DIGEST": plan.serving_digest,
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_DEFAULT_REGION": profile.compute.aws.region,
    }
    keys = (
        "API_TOKEN",
        "DATABASE_URL",
        "ACCESS_TEAM",
        "ACCESS_AUDIENCE",
        "ACCESS_EMAILS",
        "STUDIO_ORIGIN",
    )
    probe = ["python", "-m", "faraday_compute.health_probe"]
    container = {
        "name": NAME,
        "image": plan.operator_image,
        "env": [{"name": k, "value": v} for k, v in env.items()]
        + [
            {
                "name": "FARADAY_" + k,
                "valueFrom": {"secretKeyRef": {"name": plan.access_secret, "key": "FARADAY_" + k}},
            }
            for k in keys
        ],
        "ports": [{"containerPort": 8080, "name": "http"}],
        "volumeMounts": [
            {"mountPath": "/data", "name": "data"},
            {"mountPath": "/artifacts", "name": "artifacts"},
            {"mountPath": "/etc/faraday", "name": "settings", "readOnly": True},
            {"mountPath": "/tmp", "name": "tmp"},
        ],
        "resources": {
            "requests": {"cpu": "250m", "memory": "512Mi"},
            "limits": {"cpu": "2", "memory": "2Gi"},
        },
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "lifecycle": {
            "preStop": {"exec": {"command": ["python", "-m", "faraday_compute.operator_drain"]}}
        },
        "readinessProbe": {"exec": {"command": probe}, "periodSeconds": 10, "timeoutSeconds": 5},
        "startupProbe": {
            "exec": {"command": probe},
            "periodSeconds": 5,
            "timeoutSeconds": 4,
            "failureThreshold": 60,
        },
        "livenessProbe": {
            "exec": {"command": probe + ["--live"]},
            "periodSeconds": 30,
            "timeoutSeconds": 5,
        },
    }
    return {
        "serviceAccountName": plan.service_account,
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "terminationGracePeriodSeconds": 360,
        "nodeSelector": {"kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64"},
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 10000,
            "runAsGroup": 10000,
            "fsGroup": 10000,
            "fsGroupChangePolicy": "OnRootMismatch",
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "volumes": [
            {"name": "data", "persistentVolumeClaim": {"claimName": plan.data_claim}},
            {"name": "artifacts", "persistentVolumeClaim": {"claimName": plan.artifacts_claim}},
            {"name": "settings", "configMap": {"name": config}},
            {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"}},
        ],
        "containers": [container],
    }


def manifests(plan, profile, rates):
    validate(plan, profile, rates)
    labels = {"app.kubernetes.io/name": NAME}
    meta = {"name": NAME, "namespace": plan.namespace, "labels": labels}
    selector = {"matchLabels": labels}
    config = {"profile.json": profile.model_dump_json(), "rates.json": rates.model_dump_json()}
    config_name = NAME + "-" + fingerprint(config)[:16]
    dns = {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
        "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
    }
    gateway = {"podSelector": {"matchLabels": {"faraday.compute/gateway": NAME}}}
    rules = {
        "podSelector": selector,
        "policyTypes": ["Ingress", "Egress"],
        "ingress": [{"from": [gateway], "ports": [{"protocol": "TCP", "port": 8080}]}],
        "egress": [
            {"to": [dns], "ports": [{"protocol": p, "port": 53} for p in ("UDP", "TCP")]},
            {
                "to": [{"ipBlock": {"cidr": "169.254.170.23/32"}}],
                "ports": [{"protocol": "TCP", "port": 80}],
            },
            {
                "to": [{"ipBlock": {"cidr": str(c)}} for c in plan.https_cidrs],
                "ports": [{"protocol": "TCP", "port": 443}],
            },
            {
                "to": [{"ipBlock": {"cidr": str(c)}} for c in plan.database_cidrs],
                "ports": [{"protocol": "TCP", "port": 5432}],
            },
        ],
    }
    return [
        {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": meta,
            "spec": rules,
        },
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {**meta, "name": config_name},
            "immutable": True,
            "data": config,
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": meta,
            "spec": {
                "type": "ClusterIP",
                "selector": labels,
                "ports": [{"port": 8080, "targetPort": "http"}],
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": meta,
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "selector": selector,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": pod_spec(plan, profile, config_name),
                },
            },
        },
    ]


def verify_cloud(client, plan, aws, images):
    identity = client("sts").get_caller_identity()
    if identity["Account"] != aws.account_id or identity["Arn"].endswith(":root"):
        raise ValueError("Sign in as a non-root principal in the reviewed AWS account")
    eks = client("eks")
    cluster = eks.describe_cluster(name=plan.cluster)["cluster"]
    cluster_arn = f"arn:aws:eks:{aws.region}:{aws.account_id}:cluster/{plan.cluster}"
    if cluster["arn"] != cluster_arn or cluster["status"] != "ACTIVE":
        raise ValueError("The reviewed EKS cluster is unavailable")
    associations = eks.list_pod_identity_associations(
        clusterName=plan.cluster, namespace=plan.namespace, serviceAccount=plan.service_account
    )
    if len(associations["associations"]) != 1 or associations.get("nextToken"):
        raise ValueError("Expected one EKS Pod Identity association")
    assoc = eks.describe_pod_identity_association(
        clusterName=plan.cluster, associationId=associations["associations"][0]["associationId"]
    )["association"]
    if (
        assoc["roleArn"] != aws.workload_role_arn
        or assoc.get("targetRoleArn")
        or assoc["namespace"] != plan.namespace
        or assoc["serviceAccount"] != plan.service_account
    ):
        raise ValueError("The EKS workload role differs from the managed profile")
    ecr = client("ecr")
    for image in images:
        repo, digest = image.split("/", 1)[1].split("@")
        entries = ecr.describe_images(
            registryId=aws.account_id, repositoryName=repo, imageIds=[{"imageDigest": digest}]
        )["imageDetails"]
        if len(entries) != 1 or entries[0]["imageDigest"] != digest:
            raise ValueError("An approved image is unavailable")
    return cluster, assoc["associationId"]


def kubeconfig(cluster, region, profile):
    # No credentials or local kubeconfig contexts are read or persisted.
    args = [
        "--profile",
        profile,
        "--region",
        region,
        "eks",
        "get-token",
        "--cluster-name",
        cluster["name"],
        "--output",
        "json",
    ]
    return {
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": "target",
        "clusters": [
            {
                "name": "target",
                "cluster": {
                    "server": cluster["endpoint"],
                    "certificate-authority-data": cluster["certificateAuthority"]["data"],
                },
            }
        ],
        "users": [
            {
                "name": "aws",
                "user": {
                    "exec": {
                        "apiVersion": "client.authentication.k8s.io/v1beta1",
                        "command": "aws",
                        "args": args,
                        "interactiveMode": "Never",
                    }
                },
            }
        ],
        "contexts": [{"name": "target", "context": {"cluster": "target", "user": "aws"}}],
    }


def check_mounts(plan, kube, ec2):
    claims = {plan.data_claim, plan.artifacts_claim}
    binding = {}
    for name in sorted(claims):
        pvc = kube("get", "pvc", name)
        if (
            pvc["status"]["phase"] != "Bound"
            or pvc["metadata"].get("deletionTimestamp")
            or pvc["spec"]["accessModes"] not in (["ReadWriteOnce"], ["ReadWriteOncePod"])
        ):
            raise ValueError("State and artifacts require bound single-writer claims")
        pv = kube("get", "pv", pvc["spec"]["volumeName"])
        disk = pv["spec"].get("csi", {})
        uid = pvc["metadata"]["uid"]
        if (
            pv["spec"]["claimRef"]["uid"] != uid
            or pv["metadata"].get("deletionTimestamp")
            or disk.get("driver") not in {"ebs.csi.aws.com", "ebs.csi.eks.amazonaws.com"}
            or not re.fullmatch(r"vol-[0-9a-f]+", disk.get("volumeHandle", ""))
        ):
            raise ValueError("Expected the claim's own EBS volume")
        binding[name] = [uid, disk["volumeHandle"]]
    ids = {v[1] for v in binding.values()}
    volumes = ec2.describe_volumes(VolumeIds=sorted(ids))["Volumes"]
    if (
        len(ids) != 2
        or {v["VolumeId"] for v in volumes} != ids
        or len({v["AvailabilityZone"] for v in volumes}) != 1
        or not all(
            v["Encrypted"] and v["State"] == "available" and not v["Attachments"] for v in volumes
        )
    ):
        raise ValueError("Use two detached encrypted EBS volumes in the same availability zone")
    for item in kube("get", "pods,deployments,statefulsets,daemonsets,replicasets,jobs,cronjobs")[
        "items"
    ]:
        spec = item["spec"]
        if item["kind"] == "CronJob":
            spec = spec["jobTemplate"]["spec"]
        if item["kind"] != "Pod":
            if spec.get("replicas") == 0 and item["kind"] == "ReplicaSet":
                continue
            spec = spec["template"]["spec"]
        if any(
            v.get("persistentVolumeClaim", {}).get("claimName") in claims
            for v in spec.get("volumes", [])
        ):
            raise ValueError("A pod or controller still references these claims. Leave it intact.")
    return binding


def status(plan, docs, kube):
    """Check what is running without reading secrets or entering the pod."""
    policy, config, service, deployment = docs
    actual = kube("get", "deployment", NAME)
    observed = actual.get("status", {})
    spec = actual["spec"]
    if (
        actual["metadata"].get("deletionTimestamp")
        or observed.get("observedGeneration") != actual["metadata"]["generation"]
        or spec["replicas"] != 1
        or spec["strategy"]["type"] != "Recreate"
        or any(
            observed.get(k) != 1
            for k in ("replicas", "updatedReplicas", "availableReplicas", "readyReplicas")
        )
    ):
        raise ValueError("The selected deployment has not reached one ready replica")
    live = kube("get", "pods", "-l", f"app.kubernetes.io/name={NAME}")["items"]
    if len(live) != 1 or live[0]["metadata"].get("deletionTimestamp"):
        raise ValueError("Expected exactly one live operator pod")
    pod = live[0]
    containers = pod["status"].get("containerStatuses", [])
    expected = deployment["spec"]["template"]["spec"]
    mounts = {v["name"]: v for v in pod["spec"]["volumes"]}
    if (
        len(containers) != 1
        or not containers[0]["ready"]
        or containers[0]["imageID"].split("@")[-1] != plan.operator_image.split("@")[-1]
        or pod["spec"]["serviceAccountName"] != plan.service_account
        or pod["spec"]["containers"][0]["image"] != plan.operator_image
        or any(
            mounts[v["name"]].get("persistentVolumeClaim") != v["persistentVolumeClaim"]
            for v in expected["volumes"]
            if "persistentVolumeClaim" in v
        )
        or mounts["settings"]["configMap"]["name"] != config["metadata"]["name"]
        or kube("get", "configmap", config["metadata"]["name"])["data"] != config["data"]
    ):
        raise ValueError("Check the live operator image, identity, mounted volumes and settings")
    svc = kube("get", "service", NAME)["spec"]
    if (
        svc["type"] != "ClusterIP"
        or svc.get("externalIPs")
        or svc["selector"] != service["spec"]["selector"]
        or kube("get", "networkpolicy", NAME)["spec"] != policy["spec"]
    ):
        raise ValueError("Check the private service and network policy")
    return {
        "status": "ready",
        "namespace": plan.namespace,
        "deployment": NAME,
        "pod": pod["metadata"]["name"],
        "image": plan.operator_image,
    }


def deploy(plan, docs, client, kube, cluster, association, approve):
    ec2 = client("ec2")
    binding = check_mounts(plan, kube, ec2)
    service_account = kube("get", "serviceaccount", plan.service_account)
    if service_account["metadata"].get("annotations", {}).get("eks.amazonaws.com/role-arn"):
        raise ValueError("Conflicting service account credential sources")
    for doc in docs:
        kube("create", "--dry-run=server", "-f", "-", body=doc)
    digest = fingerprint(
        [
            cluster["arn"],
            cluster["certificateAuthority"]["data"],
            service_account["metadata"]["uid"],
            association,
            binding,
            docs,
        ]
    )
    if approve is None:
        return {"status": "checked", "install_sha256": digest}
    if approve != digest:
        raise ValueError("Cluster, storage or release changed. Review the new check.")
    for doc in docs:
        if doc["kind"] == "Deployment" and binding != check_mounts(plan, kube, ec2):
            raise ValueError("Storage changed before activation. Inspect the staged resources.")
        kube("create", "-f", "-", body=doc)
    return {"status": "created", "deployment": NAME, "namespace": plan.namespace}


def execute(args):
    plan = Install.model_validate_json(args.install.read_bytes())
    profile = ManagedProfile.model_validate_json(args.managed.read_bytes())
    rates = SageMakerRates.model_validate_json(args.rates.read_bytes())
    docs = manifests(plan, profile, rates)
    if args.action == "render":
        return {"apiVersion": "v1", "kind": "List", "items": docs}
    if not args.profile or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", args.profile):
        raise ValueError("Specify an AWS CLI profile")
    aws = profile.compute.aws
    session = botocore.session.Session(profile=args.profile)

    def client(name):
        return session.create_client(
            name,
            region_name=aws.region,
            config=Config(ignore_configured_endpoint_urls=True, retries={"total_max_attempts": 2}),
        )

    serving = aws.serving_image.split("@")[0] + "@" + plan.serving_digest
    cluster, assoc = verify_cloud(
        client, plan, aws, [plan.operator_image, profile.compute.worker_image, serving]
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "kubeconfig"
        path.write_text(json.dumps(kubeconfig(cluster, aws.region, args.profile)))

        def kube(*params, body=None):
            command = [
                "kubectl",
                "--kubeconfig",
                str(path),
                "-n",
                plan.namespace,
                "--request-timeout=30s",
                *params,
                "-o",
                "json",
            ]
            result = subprocess.run(
                command,
                timeout=55,
                input=json.dumps(body) if body else None,
                text=True,
                capture_output=True,
                env={**os.environ, "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true"},
            )
            if result.returncode:
                raise ValueError(
                    "kubectl " + params[0] + " failed. Check access and existing resources."
                )
            return json.loads(result.stdout)

        if args.action == "status":
            return status(plan, docs, kube)
        return deploy(plan, docs, client, kube, cluster, assoc, args.approve)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("render", "check", "install", "status"))
    for name in ("install", "managed", "rates"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--profile")
    parser.add_argument("--approve")
    args = parser.parse_args()
    if (args.action == "install") != bool(args.approve):
        parser.error("Only install requires --approve with the exact check digest")
    try:
        print(json.dumps(execute(args), indent=2))
    except (
        BotoCoreError,
        ClientError,
        ValidationError,
        KeyError,
        OSError,
        subprocess.TimeoutExpired,
    ) as exc:
        raise SystemExit(
            f"Check AWS access, deployment inputs and resources ({type(exc).__name__})"
        ) from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
