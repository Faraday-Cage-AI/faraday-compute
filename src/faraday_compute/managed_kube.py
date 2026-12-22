"""Private Kubernetes execution for managed runs on operator-qualified GPU pools.

A run request cannot supply a namespace, image, PVC, URL or command. Run ownership,
content digests and Kubernetes UIDs are checked before observing or deleting work.
"""

import base64
import json
import os
import re
from decimal import Decimal

import yaml

from .customer_compute import check_cluster
from .kubernetes import ClusterError, Kubernetes
from .model_snapshot import plain_path
from .render import POOL
from .source_data import encode, sha

RUN = "faraday.compute/managed-run"
ROLE = "faraday.compute/managed-role"
CONTRACT = "faraday.compute/contract-sha256"


def matches_contract(expected, actual, key=""):
    """Compare authored fields while allowing API defaulting and quantity normalization."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            k in actual and matches_contract(v, actual[k], k) for k, v in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(expected) == len(actual)
            and all(matches_contract(a, b, key) for a, b in zip(expected, actual, strict=True))
        )
    if key in {"cpu", "memory", "storage", "ephemeral-storage", "sizeLimit"}:

        def quantity(value):
            number, suffix = re.fullmatch(r"([0-9.]+)(m|Ki|Mi|Gi|Ti|k|M|G|T)?", str(value)).groups()
            factor = {
                None: 1,
                "m": Decimal("0.001"),
                "Ki": 1024,
                "Mi": 1024**2,
                "Gi": 1024**3,
                "Ti": 1024**4,
                "k": 1000,
                "M": 1000**2,
                "G": 1000**3,
                "T": 1000**4,
            }[suffix]
            return Decimal(number) * factor

        try:
            return quantity(expected) == quantity(actual)
        except (ValueError, AttributeError):
            return False
    return expected == actual


class ManagedKubernetes:
    def __init__(self, settings, profile, driver=None):
        self.settings, self.profile = settings, profile
        self.compute = profile.compute
        self.driver = driver or Kubernetes(settings)

    def preflight(self):
        self.driver.require_writes()
        if self.settings.context != self.compute.context:
            raise ClusterError("Managed compute context does not match the operator context")
        if not self.settings.network_policy_verified or not self.compute.network_policy_verified:
            raise ClusterError("Qualify network isolation before enabling managed compute")
        root = plain_path(self.compute.shared_root)
        state = self.settings.data_dir.resolve()
        if (
            not root.is_mount()
            or not root.is_dir()
            or not os.access(root, os.W_OK | os.X_OK)
            or root == state
            or root.is_relative_to(state)
            or state.is_relative_to(root)
        ):
            raise ClusterError("Mount writable shared artifacts separately from operator state")
        if self.profile.customer_cloud:
            check_cluster(self.driver, self.profile)
            return
        namespace = json.loads(
            self.driver.run("get", "namespace", self.compute.namespace, "-o", "json")
        )
        if (
            namespace["metadata"].get("labels", {}).get("faraday.compute/tenant")
            != self.profile.tenant
        ):
            raise ClusterError("Managed namespace does not belong to this workspace")
        volume = json.loads(
            self.driver.run(
                "get", "pvc", self.compute.volume_claim, "-n", self.compute.namespace, "-o", "json"
            )
        )
        if volume.get("status", {}).get("phase") != "Bound" or "ReadWriteMany" not in volume.get(
            "spec", {}
        ).get("accessModes", []):
            raise ClusterError("Managed artifacts require a Bound, qualified shared-volume claim")
        # Do not require an already running GPU node: the scheduler may trigger a
        # qualified pool's scale-from-zero policy. Actual scheduling remains visible
        # as pending and consumes the run's bounded provisioning deadline.

    def _resource(self, kind, name):
        raw = self.driver.run(
            "get", kind, name, "-n", self.compute.namespace, "--ignore-not-found", "-o", "json"
        )
        return json.loads(raw) if raw.strip() else None

    @staticmethod
    def _owned(resource, identifier, role, digest=None, uid=None):
        metadata = resource["metadata"]
        labels = metadata.get("labels", {})
        if (
            labels.get(RUN) != identifier
            or labels.get(ROLE) != role
            or (digest and metadata.get("annotations", {}).get(CONTRACT) != digest)
            or (uid and metadata.get("uid") != uid)
        ):
            raise ClusterError("Managed resource ownership or identity changed")

    def ensure(self, resource, *, allow_create, uid=None):
        metadata = resource["metadata"]
        identifier, role = metadata["labels"][RUN], metadata["labels"][ROLE]
        digest = metadata["annotations"][CONTRACT]
        current = self._resource(resource["kind"], metadata["name"])
        if current:
            self._owned(current, identifier, role, digest, uid)
            if not matches_contract(resource, current):
                raise ClusterError("Managed resource differs from its recorded contract")
            return {
                "kind": resource["kind"],
                "name": metadata["name"],
                "uid": current["metadata"]["uid"],
            }
        if not allow_create or uid:
            raise ClusterError(
                "A previously dispatched resource is absent; do not recreate uncertain work"
            )
        self.driver.require_writes()
        check_cluster(self.driver, self.profile)
        try:
            self.driver.run("create", "-f", "-", "-o", "name", stdin=yaml.safe_dump(resource))
        except ClusterError:
            # The API may have committed despite a lost response. Observe the exact
            # named object once; never turn an uncertain submission into a new job.
            current = self._resource(resource["kind"], metadata["name"])
            if not current:
                raise ClusterError(
                    "Submission outcome is unknown; inspect the recorded resource"
                ) from None
        else:
            current = self._resource(resource["kind"], metadata["name"])
        if not current:
            raise ClusterError("Submitted resource is not observable")
        self._owned(current, identifier, role, digest)
        if not matches_contract(resource, current):
            raise ClusterError("Submitted resource differs from its recorded contract")
        return {
            "kind": resource["kind"],
            "name": metadata["name"],
            "uid": current["metadata"]["uid"],
        }

    def observe(self, identifier, role, receipt):
        resource = self._resource(receipt["kind"], receipt["name"])
        if not resource:
            return {"phase": "absent"}
        self._owned(resource, identifier, role, uid=receipt["uid"])
        status = resource.get("status", {})
        conditions = {
            c.get("type") for c in status.get("conditions", []) if c.get("status") == "True"
        }
        phase = (
            "succeeded"
            if "Complete" in conditions
            else "failed"
            if "Failed" in conditions
            else "running"
            if status.get("active", 0)
            else "pending"
        )
        state = {"phase": phase, "uid": receipt["uid"]}
        if self.profile.customer_cluster and receipt["kind"] == "Job":
            # Price the whole verified Job at the approved cluster rate. The
            # operator freezes this evidence before the Job can be removed.
            usage = {
                "basis": "kubernetes_job",
                "hourly_usd": str(self.compute.full_hourly_usd),
                "created_at": resource["metadata"].get("creationTimestamp"),
            }
            if role == "training" and phase == "succeeded":
                state["training_usage"] = {**usage, "completed_at": status.get("completionTime")}
            elif role == "candidate" and phase in ("running", "pending"):
                state["serving_usage"] = usage
        return state

    def remove(self, identifier, role, receipt):
        resource = self._resource(receipt["kind"], receipt["name"])
        if not resource:
            if receipt["kind"] == "Job":
                pods = json.loads(
                    self.driver.run(
                        "get",
                        "pods",
                        "-n",
                        self.compute.namespace,
                        "-l",
                        f"{RUN}={identifier},{ROLE}={role}",
                        "-o",
                        "json",
                    )
                )
                for pod in pods.get("items", []):
                    self._owned(pod, identifier, role)
                    if not any(
                        r.get("uid") == receipt["uid"]
                        for r in pod["metadata"].get("ownerReferences", [])
                    ):
                        raise ClusterError(
                            "A worker pod has a different owner; cleanup is unconfirmed"
                        )
                    if pod.get("status", {}).get("phase") not in {"Succeeded", "Failed"}:
                        return False
            return True
        self._owned(resource, identifier, role, uid=receipt["uid"])
        self.driver.require_writes()
        # API UID preconditions prevent a replaced object from being deleted between
        # our read and delete. kubectl delete does not expose that option directly.
        group, plural = {
            "Job": ("/apis/batch/v1", "jobs"),
            "ConfigMap": ("/api/v1", "configmaps"),
            "Secret": ("/api/v1", "secrets"),
            "Service": ("/api/v1", "services"),
            "NetworkPolicy": ("/apis/networking.k8s.io/v1", "networkpolicies"),
        }[receipt["kind"]]
        path = f"{group}/namespaces/{self.compute.namespace}/{plural}/{receipt['name']}"
        self.driver.run(
            "delete",
            "--raw",
            path,
            "-f",
            "-",
            stdin=json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "DeleteOptions",
                    "propagationPolicy": "Foreground",
                    "preconditions": {"uid": receipt["uid"]},
                }
            ),
        )
        return False

    def resources(self, run, role, config, lifetime_seconds, *, token=None):
        identifier = run["id"]
        output_id = identifier
        if "serving_from" in run:
            # Only the original verified export can be mounted, never a caller path.
            link = run["serving_from"]
            output_id = link["run_id"]
            binding = run["result"]["checkpoint_binding"]
            if (
                not self.profile.customer_cluster
                or role != "candidate"
                or not re.fullmatch("[a-f0-9]{32}", output_id)
                or output_id == identifier
                or binding["run_id"] != output_id
                or binding["tenant"] != run["tenant"]
                or config["binding.json"] != binding
                or link["artifact_sha256"] != run["result"]["artifact"]["sha256"]
            ):
                raise ClusterError("The session no longer matches its saved checkpoint")
        name = f"fc-{identifier}-{role}"
        labels = {RUN: identifier, ROLE: role, "faraday.compute/tenant": run["tenant"]}
        namespace = self.compute.namespace

        def resource(kind, spec, suffix=""):
            body = {
                "apiVersion": "batch/v1"
                if kind == "Job"
                else "networking.k8s.io/v1"
                if kind == "NetworkPolicy"
                else "v1",
                "kind": kind,
                "metadata": {"name": name + suffix, "namespace": namespace, "labels": labels},
                **spec,
            }
            body["metadata"]["annotations"] = {CONTRACT: sha(encode(body))}
            return body

        controls = {key: json.dumps(value, sort_keys=True) for key, value in config.items()}
        documents = [resource("ConfigMap", {"immutable": True, "data": controls})]
        volumes = [
            {
                "name": "artifacts",
                "persistentVolumeClaim": {"claimName": self.compute.volume_claim},
            },
            {"name": "control", "configMap": {"name": name}},
            {"name": "tmp", "emptyDir": {"sizeLimit": "1Gi"}},
        ]
        mounts = [
            {"name": "control", "mountPath": "/control", "readOnly": True},
            {"name": "tmp", "mountPath": "/tmp"},
            {"name": "artifacts", "mountPath": "/claims", "subPath": f"runs/{identifier}/claims"},
        ]
        if role == "training":
            for path, subpath, readonly in (
                ("/model", f"models/{run['model']['sha256']}", True),
                ("/inputs", f"runs/{identifier}/inputs", True),
                ("/output", f"runs/{identifier}/output", False),
            ):
                mounts.append(
                    {
                        "name": "artifacts",
                        "mountPath": path,
                        "subPath": subpath,
                        "readOnly": readonly,
                    }
                )
            if run["request"]["reward_model"]:
                reward = next(
                    m for m in self.profile.models if m.name == run["request"]["reward_model"]
                )
                mounts.append(
                    {
                        "name": "artifacts",
                        "mountPath": "/reward",
                        "subPath": f"models/{reward.sha256}",
                        "readOnly": True,
                    }
                )
            args = ["--config", "/control/training.json"]
        else:
            if token is None:
                raise ValueError("Candidate serving requires its private credential")
            documents.append(
                resource(
                    "Secret",
                    {
                        "immutable": True,
                        "type": "Opaque",
                        "data": {"token": base64.b64encode(token.encode()).decode()},
                    },
                )
            )
            volumes.append(
                {"name": "credential", "secret": {"secretName": name, "defaultMode": 0o440}}
            )
            mounts.extend(
                [
                    {
                        "name": "artifacts",
                        "mountPath": "/output",
                        "subPath": f"runs/{output_id}/output",
                        "readOnly": True,
                    },
                    {"name": "credential", "mountPath": "/credential", "readOnly": True},
                ]
            )
            args = [
                "--artifact",
                "/output",
                "--binding",
                "/control/binding.json",
                "--sha256",
                run["result"]["artifact"]["sha256"],
                "--limits",
                "/control/limits.json",
                "--token-file",
                "/credential/token",
                "--host",
                "0.0.0.0",
                "--port",
                "8000",
            ]
            documents.append(
                resource(
                    "Service",
                    {
                        "spec": {
                            "type": "ClusterIP",
                            "selector": labels,
                            "ports": [{"port": 8000, "targetPort": 8000, "protocol": "TCP"}],
                        }
                    },
                )
            )
        ingress = (
            []
            if role == "training"
            else [
                {
                    "from": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {
                                    "kubernetes.io/metadata.name": self.compute.controller_namespace
                                }
                            },
                            "podSelector": {"matchLabels": self.compute.controller_selector},
                        }
                    ],
                    "ports": [{"protocol": "TCP", "port": 8000}],
                }
            ]
        )
        documents.append(
            resource(
                "NetworkPolicy",
                {
                    "spec": {
                        "podSelector": {"matchLabels": labels},
                        "policyTypes": ["Ingress", "Egress"],
                        "ingress": ingress,
                        "egress": [],
                    }
                },
            )
        )
        resources = {
            "cpu": f"{self.compute.cpu_millis}m",
            "memory": f"{self.compute.memory_mib}Mi",
            "nvidia.com/gpu": str(self.compute.gpu_count),
            "ephemeral-storage": "2Gi",
        }
        pool = self.compute.training_pool if role == "training" else self.compute.inference_pool
        container = {
            "name": "workload",
            "image": self.compute.worker_image,
            "imagePullPolicy": "IfNotPresent",
            "command": ["python", "-m", "faraday_compute.managed_job"],
            "args": ["--role", role, "--claims", "/claims", "--", *args],
            "resources": {"requests": resources, "limits": resources},
            "volumeMounts": mounts,
            "securityContext": {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            },
            "env": [
                {"name": key, "value": value}
                for key, value in {
                    "HF_HUB_OFFLINE": "1",
                    "HF_DATASETS_OFFLINE": "1",
                    "HF_HUB_DISABLE_TELEMETRY": "1",
                    "DO_NOT_TRACK": "1",
                    "HF_HOME": "/tmp/huggingface",
                    "WANDB_MODE": "disabled",
                }.items()
            ],
        }
        documents.append(
            resource(
                "Job",
                {
                    "spec": {
                        "parallelism": 1,
                        "completions": 1,
                        "backoffLimit": 0,
                        "podReplacementPolicy": "Failed",
                        "activeDeadlineSeconds": lifetime_seconds,
                        "template": {
                            "metadata": {"labels": labels},
                            "spec": {
                                "automountServiceAccountToken": False,
                                "restartPolicy": "Never",
                                "terminationGracePeriodSeconds": 5,
                                "securityContext": {
                                    "runAsNonRoot": True,
                                    "runAsUser": 10000,
                                    "runAsGroup": 10000,
                                    "fsGroup": 10000,
                                    "seccompProfile": {"type": "RuntimeDefault"},
                                },
                                "nodeSelector": {
                                    POOL: pool,
                                    "kubernetes.io/os": "linux",
                                    "kubernetes.io/arch": self.compute.worker_arch,
                                },
                                "tolerations": [
                                    {
                                        "key": POOL,
                                        "operator": "Equal",
                                        "value": pool,
                                        "effect": "NoSchedule",
                                    }
                                ],
                                "volumes": volumes,
                                "containers": [container],
                            },
                        },
                    }
                },
            )
        )
        return documents
