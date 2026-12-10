"""Render reviewed AWS storage and controller wiring without provisioning anything.

Per Datta, Compute build chat, 9 December 2026: infrastructure belongs to the
operator; customers choose data, model, method and budget. This bundle is reviewed
separately from enabling managed runs. It contains no GPU pool or executable Job.
"""

import ipaddress
import json
from pathlib import PurePosixPath
from typing import Annotated

import yaml
from pydantic import Field, field_validator

from .managed_models import ManagedProfile
from .models import KubeName, StrictModel
from .source_data import encode, sha

TENANT = "faraday.compute/tenant"
MANAGED = "faraday.compute/managed-setup"
IDENTITY_PATH = "/var/run/secrets/faraday-managed"
CONFIG_PATH = "/etc/faraday-managed"


class ManagedAWSSetup(StrictModel):
    aws_account_id: str = Field(pattern=r"^[0-9]{12}$")
    aws_region: str = Field(pattern=r"^[a-z]{2}(?:-[a-z]+)+-[0-9]+$")
    efs_filesystem_id: str = Field(pattern=r"^fs-(?:[a-f0-9]{8}|[a-f0-9]{17})$")
    efs_access_point_id: str = Field(pattern=r"^fsap-[a-f0-9]{17}$")
    operator_claim: KubeName
    operator_container: KubeName
    service_account: KubeName
    api_server_cidrs: list[str] = Field(min_length=1, max_length=16)
    storage_gib: Annotated[int, Field(strict=True, ge=1, le=16384)] = 100
    approval_ref: str = Field(min_length=1, max_length=1000)

    @field_validator("service_account")
    @classmethod
    def dedicated_identity(cls, value):
        if value == "default":
            raise ValueError("Use a dedicated operator service account")
        return value

    @field_validator("api_server_cidrs")
    @classmethod
    def private_api_hosts(cls, values):
        private = [
            ipaddress.ip_network(cidr)
            for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
        ]
        for value in values:
            network = ipaddress.ip_network(value, strict=True)
            if network.num_addresses != 1 or not any(
                network.version == allowed.version and network.subnet_of(allowed)
                for allowed in private
            ):
                raise ValueError("Use individual private API destination IPs (/32 or /128)")
        if len(set(values)) != len(values):
            raise ValueError("API destination IPs must be distinct")
        return values


def prepare_managed_aws(profile: ManagedProfile, setup: ManagedAWSSetup) -> dict:
    compute = profile.compute
    if compute.backend != "kubernetes":
        raise ValueError("AWS preparation requires a Kubernetes compute profile")
    if compute.namespace == "default" or compute.namespace.startswith("kube-"):
        raise ValueError("Use a dedicated worker namespace, never default or kube-system")
    if compute.namespace == compute.controller_namespace:
        raise ValueError("This AWS bundle uses separate worker and operator namespaces")
    root = PurePosixPath(str(compute.shared_root))
    reserved = ("/app", "/data", "/backups", "/tmp", "/etc", "/var", "/usr", "/proc", "/sys")
    if (
        ".." in root.parts
        or str(root) == "/"
        or any(root == PurePosixPath(path) or root.is_relative_to(path) for path in reserved)
    ):
        raise ValueError("Mount artifacts separately from operator files, state and temporary data")
    digest = sha(encode({"profile": profile.model_dump(mode="json"), **setup.model_dump()}))
    name = "faraday-managed-" + digest[:12]
    worker, operator = compute.namespace, compute.controller_namespace
    labels = {TENANT: profile.tenant, MANAGED: digest[:12]}

    def resource(kind, body, *, resource_name=name, namespace=None, version="v1"):
        return {
            "apiVersion": version,
            "kind": kind,
            "metadata": {
                "name": resource_name,
                **({"namespace": namespace} if namespace else {}),
                "labels": labels,
            },
            **body,
        }

    documents = [
        resource("Namespace", {}, resource_name=worker),
        resource(
            "NetworkPolicy",
            {
                "spec": {
                    "podSelector": {},
                    "policyTypes": ["Ingress", "Egress"],
                    "ingress": [],
                    "egress": [],
                }
            },
            namespace=worker,
            version="networking.k8s.io/v1",
        ),
        resource(
            "ResourceQuota",
            {
                "spec": {
                    "hard": {
                        "requests.nvidia.com/gpu": str(compute.gpu_count * profile.max_active_runs),
                    }
                }
            },
            namespace=worker,
        ),
    ]
    documents[0]["metadata"]["labels"] = {
        **labels,
        "pod-security.kubernetes.io/enforce": "restricted",
        "pod-security.kubernetes.io/enforce-version": "v1.31",
    }
    documents[2]["spec"]["hard"].update(
        {
            "requests.cpu": f"{compute.cpu_millis * profile.max_active_runs}m",
            "requests.memory": f"{compute.memory_mib * profile.max_active_runs}Mi",
            "pods": str(2 * profile.max_active_runs),
            "count/jobs.batch": str(2 * profile.max_active_runs),
        }
    )
    handle = f"{setup.efs_filesystem_id}::{setup.efs_access_point_id}"
    storage = []
    for role, namespace, claim in (
        ("worker", worker, compute.volume_claim),
        ("operator", operator, setup.operator_claim),
    ):
        pv = f"{name}-{role}"
        storage.append({"namespace": namespace, "claim": claim, "volume": pv})
        documents.extend(
            [
                resource(
                    "PersistentVolume",
                    {
                        "spec": {
                            "capacity": {"storage": f"{setup.storage_gib}Gi"},
                            "volumeMode": "Filesystem",
                            "accessModes": ["ReadWriteMany"],
                            "persistentVolumeReclaimPolicy": "Retain",
                            "storageClassName": "",
                            "claimRef": {"namespace": namespace, "name": claim},
                            "mountOptions": ["tls"],
                            "csi": {"driver": "efs.csi.aws.com", "volumeHandle": handle},
                        }
                    },
                    resource_name=pv,
                ),
                resource(
                    "PersistentVolumeClaim",
                    {
                        "spec": {
                            "volumeName": pv,
                            "storageClassName": "",
                            "volumeMode": "Filesystem",
                            "accessModes": ["ReadWriteMany"],
                            "resources": {"requests": {"storage": f"{setup.storage_gib}Gi"}},
                        }
                    },
                    resource_name=claim,
                    namespace=namespace,
                ),
            ]
        )
    subject = [{"kind": "ServiceAccount", "name": setup.service_account, "namespace": operator}]
    rbac_version = "rbac.authorization.k8s.io/v1"

    def binding(kind, namespace=None):
        role_kind = "Role" if kind == "RoleBinding" else "ClusterRole"
        return resource(
            kind,
            {
                "subjects": subject,
                "roleRef": {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": role_kind,
                    "name": name,
                },
            },
            namespace=namespace,
            version=rbac_version,
        )

    documents.extend(
        [
            resource(
                "ServiceAccount",
                {"automountServiceAccountToken": False},
                resource_name=setup.service_account,
                namespace=operator,
            ),
            resource(
                "Role",
                {
                    "rules": [
                        {
                            "apiGroups": ["batch"],
                            "resources": ["jobs"],
                            "verbs": ["get", "create", "delete"],
                        },
                        {
                            "apiGroups": [""],
                            "resources": ["configmaps", "secrets", "services"],
                            "verbs": ["get", "create", "delete"],
                        },
                        {
                            "apiGroups": ["networking.k8s.io"],
                            "resources": ["networkpolicies"],
                            "verbs": ["get", "create", "delete"],
                        },
                        {"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list"]},
                        {
                            "apiGroups": [""],
                            "resources": ["persistentvolumeclaims"],
                            "resourceNames": [compute.volume_claim],
                            "verbs": ["get"],
                        },
                    ]
                },
                namespace=worker,
                version=rbac_version,
            ),
            binding("RoleBinding", worker),
            resource(
                "Role",
                {
                    "rules": [
                        {
                            "apiGroups": [""],
                            "resources": ["persistentvolumeclaims"],
                            "resourceNames": [setup.operator_claim],
                            "verbs": ["get"],
                        },
                    ]
                },
                namespace=operator,
                version=rbac_version,
            ),
            binding("RoleBinding", operator),
            resource(
                "ClusterRole",
                {
                    "rules": [
                        {
                            "apiGroups": [""],
                            "resources": ["namespaces"],
                            "resourceNames": [worker],
                            "verbs": ["get"],
                        },
                        {
                            "apiGroups": [""],
                            "resources": ["persistentvolumes"],
                            "resourceNames": [item["volume"] for item in storage],
                            "verbs": ["get"],
                        },
                        {
                            "apiGroups": ["storage.k8s.io"],
                            "resources": ["csidrivers"],
                            "resourceNames": ["efs.csi.aws.com"],
                            "verbs": ["get"],
                        },
                    ]
                },
                version=rbac_version,
            ),
            binding("ClusterRoleBinding"),
        ]
    )
    kubeconfig = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [
            {
                "name": name,
                "cluster": {
                    "server": "https://kubernetes.default.svc",
                    "certificate-authority": f"{IDENTITY_PATH}/ca.crt",
                },
            }
        ],
        "contexts": [
            {
                "name": compute.context,
                "context": {
                    "cluster": name,
                    "user": name,
                    "namespace": worker,
                },
            }
        ],
        "users": [{"name": name, "user": {"tokenFile": f"{IDENTITY_PATH}/token"}}],
        "current-context": compute.context,
    }
    documents.extend(
        [
            resource(
                "ConfigMap",
                {
                    "immutable": True,
                    "data": {
                        "kubeconfig": yaml.safe_dump(kubeconfig, sort_keys=False),
                        "profile.json": json.dumps(profile.model_dump(mode="json"), indent=2),
                        "setup.json": json.dumps(setup.model_dump(mode="json"), indent=2),
                    },
                },
                namespace=operator,
            ),
            resource(
                "NetworkPolicy",
                {
                    "spec": {
                        "podSelector": {"matchLabels": compute.controller_selector},
                        "policyTypes": ["Egress"],
                        "egress": [
                            {
                                "to": [
                                    {"ipBlock": {"cidr": cidr}} for cidr in setup.api_server_cidrs
                                ],
                                "ports": [{"protocol": "TCP", "port": 443}],
                            },
                            {
                                "to": [
                                    {
                                        "namespaceSelector": {
                                            "matchLabels": {
                                                "kubernetes.io/metadata.name": worker,
                                            }
                                        },
                                        "podSelector": {
                                            "matchLabels": {
                                                "faraday.compute/managed-role": "candidate"
                                            }
                                        },
                                    }
                                ],
                                "ports": [{"protocol": "TCP", "port": 8000}],
                            },
                            {
                                "to": [
                                    {
                                        "namespaceSelector": {
                                            "matchLabels": {
                                                "kubernetes.io/metadata.name": "kube-system",
                                            }
                                        },
                                        "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                                    }
                                ],
                                "ports": [
                                    {"protocol": protocol, "port": 53}
                                    for protocol in ("UDP", "TCP")
                                ],
                            },
                        ],
                    }
                },
                namespace=operator,
                version="networking.k8s.io/v1",
            ),
        ]
    )
    patch = {
        "spec": {
            "template": {
                "spec": {
                    "serviceAccountName": setup.service_account,
                    "automountServiceAccountToken": False,
                    "securityContext": {"fsGroup": 10000},
                    "volumes": [
                        {
                            "name": "managed-artifacts",
                            "persistentVolumeClaim": {
                                "claimName": setup.operator_claim,
                            },
                        },
                        {
                            "name": "managed-config",
                            "configMap": {"name": name, "defaultMode": 0o444},
                        },
                        {
                            "name": "managed-identity",
                            "projected": {
                                "defaultMode": 0o440,
                                "sources": [
                                    {
                                        "serviceAccountToken": {
                                            "path": "token",
                                            "expirationSeconds": 3600,
                                        }
                                    },
                                    {
                                        "configMap": {
                                            "name": "kube-root-ca.crt",
                                            "items": [
                                                {"key": "ca.crt", "path": "ca.crt"},
                                            ],
                                        }
                                    },
                                ],
                            },
                        },
                    ],
                    "containers": [
                        {
                            "name": setup.operator_container,
                            "env": [
                                {"name": "KUBECONFIG", "value": f"{CONFIG_PATH}/kubeconfig"},
                                {"name": "FARADAY_KUBE_CONTEXT", "value": compute.context},
                            ],
                            "volumeMounts": [
                                {
                                    "name": "managed-artifacts",
                                    "mountPath": str(compute.shared_root),
                                },
                                {
                                    "name": "managed-config",
                                    "mountPath": CONFIG_PATH,
                                    "readOnly": True,
                                },
                                {
                                    "name": "managed-identity",
                                    "mountPath": IDENTITY_PATH,
                                    "readOnly": True,
                                },
                            ],
                        }
                    ],
                }
            }
        }
    }
    return {
        "digest": digest,
        "context": compute.context,
        "declared_aws_account_id": setup.aws_account_id,
        "declared_aws_region": setup.aws_region,
        "resources": documents,
        "operator_deployment_patch": patch,
        "storage": storage,
        "cluster_changed": False,
        "workload_started": False,
        "cloud_run_qualified": False,
        "next_steps": [
            "Verify the AWS account and encrypted EFS access point, including UID/GID "
            "10000 access.",
            "Review both namespace-scoped claims, limited permissions and existing "
            "operator mounts.",
            "Review API destination IPs and CNI service translation; qualify network isolation.",
            "Apply the reviewed resources and merge the pod patch through the existing "
            "deployment manager.",
            "Run managed doctor inside the operator. The bundle does not enable managed runs.",
            "Qualify the pinned GPU image, model, pool, cost limits and full run "
            "lifecycle before enabling.",
        ],
    }
