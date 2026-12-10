"""Pure manifest generation. Rendering never contacts a cluster."""

import json
from pathlib import Path
from typing import Any

from .models import EvaluationSpec, ModelSpec, Spec, TrainingSpec
from .training_artifact import binding_for

LABEL = "faraday.compute/plan"
POOL = "faraday.compute/pool"
NAMESPACE_LABEL = "kubernetes.io/metadata.name"


def namespace_for(spec: Spec, plan_id: str) -> str:
    return f"fc-{spec.tenant}-{spec.name}-{plan_id[:8]}"


def render(spec: Spec, plan_id: str) -> list[dict[str, Any]]:
    namespace = namespace_for(spec, plan_id)
    labels = {
        "app.kubernetes.io/managed-by": "faraday-compute",
        LABEL: plan_id,
        "faraday.compute/tenant": spec.tenant,
    }
    namespace_labels = labels.copy()
    if isinstance(spec, EvaluationSpec):
        namespace_labels["faraday.compute/inference-client"] = spec.tenant
        labels["faraday.compute/inference-client"] = "true"

    def obj(api: str, kind: str, name: str, **body: Any) -> dict[str, Any]:
        return {
            "apiVersion": api,
            "kind": kind,
            "metadata": {"name": name, "namespace": namespace, "labels": labels.copy()},
            **body,
        }

    resources = {
        "cpu": f"{spec.resources.cpu_millis}m",
        "memory": f"{spec.resources.memory_mib}Mi",
        "ephemeral-storage": f"{spec.resources.ephemeral_storage_mib}Mi",
    }
    if isinstance(spec, ModelSpec):
        resources["nvidia.com/gpu"] = str(spec.gpu_count)
    elif isinstance(spec, TrainingSpec):
        resources["nvidia.com/gpu"] = "1"

    quota = {
        f"{mode}.{key}": value
        for mode in ("requests", "limits")
        for key, value in resources.items()
        if key != "nvidia.com/gpu"
    }
    quota.update({"pods": "1", "services": "1", "count/jobs.batch": "1"})
    if isinstance(spec, ModelSpec):
        quota["requests.nvidia.com/gpu"] = str(spec.gpu_count)
    elif isinstance(spec, TrainingSpec):
        quota["requests.nvidia.com/gpu"] = "1"

    documents = [
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {
                "name": namespace,
                "labels": {
                    **namespace_labels,
                    "pod-security.kubernetes.io/enforce": "restricted",
                    "pod-security.kubernetes.io/enforce-version": "v1.31",
                    "pod-security.kubernetes.io/audit": "restricted",
                    "pod-security.kubernetes.io/warn": "restricted",
                },
            },
        },
        obj(
            "networking.k8s.io/v1",
            "NetworkPolicy",
            "default-deny",
            spec={
                "podSelector": {},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [],
                "egress": [],
            },
        ),
        obj("v1", "ResourceQuota", "budget", spec={"hard": quota}),
        obj("v1", "ServiceAccount", "workload", automountServiceAccountToken=False),
    ]

    container: dict[str, Any] = {
        "name": "workload",
        "image": spec.image,
        "imagePullPolicy": "IfNotPresent",
        "resources": {"requests": resources.copy(), "limits": resources.copy()},
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "env": [
            {"name": "HOME", "value": "/tmp"},
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        ],
        "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],
    }
    pod: dict[str, Any] = {
        "serviceAccountName": "workload",
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 10000,
            "runAsGroup": 10000,
            "fsGroup": 10000,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [container],
        "volumes": [
            {
                "name": "tmp",
                "emptyDir": {
                    "sizeLimit": f"{spec.resources.ephemeral_storage_mib}Mi",
                },
            }
        ],
        "terminationGracePeriodSeconds": 15,
    }

    if isinstance(spec, EvaluationSpec):
        pod.update(
            {
                "restartPolicy": "Never",
                "nodeSelector": {POOL: "evaluation"},
                "tolerations": [
                    {
                        "key": POOL,
                        "operator": "Equal",
                        "value": "evaluation",
                        "effect": "NoSchedule",
                    }
                ],
            }
        )
        pod["volumes"].extend(
            [
                {
                    "name": "dataset",
                    "persistentVolumeClaim": {
                        "claimName": spec.dataset_pvc,
                        "readOnly": True,
                    },
                },
                {"name": "runner", "configMap": {"name": "evaluation-runner"}},
            ]
        )
        container["volumeMounts"].extend(
            [
                {"name": "dataset", "mountPath": "/datasets", "readOnly": True},
                {"name": "runner", "mountPath": "/runner", "readOnly": True},
            ]
        )
        container["env"].append(
            {
                "name": "FARADAY_INFERENCE_API_KEY",
                "valueFrom": {
                    "secretKeyRef": {"name": spec.api_key_secret, "key": "api-key"},
                },
            }
        )
        endpoint = f"http://{spec.target_service}.{spec.target_namespace}.svc.cluster.local:8000/v1"
        container["command"] = ["python", "/runner/evaluator.py"]
        container["args"] = [
            "--dataset",
            spec.dataset_path,
            "--dataset-sha256",
            spec.dataset_sha256,
            "--base-url",
            endpoint,
            "--model",
            spec.served_model_name,
            "--metric",
            spec.metric,
            "--min-score",
            str(spec.min_score),
            "--max-samples",
            str(spec.max_samples),
            "--max-tokens",
            str(spec.max_tokens),
            "--request-timeout-seconds",
            str(spec.request_timeout_seconds),
        ]
        documents.extend(
            [
                obj(
                    "v1",
                    "ConfigMap",
                    "evaluation-runner",
                    immutable=True,
                    data={"evaluator.py": Path(__file__).with_name("evaluator.py").read_text()},
                ),
                obj(
                    "networking.k8s.io/v1",
                    "NetworkPolicy",
                    "evaluation-egress",
                    spec={
                        "podSelector": {"matchLabels": {LABEL: plan_id}},
                        "policyTypes": ["Egress"],
                        "egress": [
                            {
                                "to": [
                                    {
                                        "namespaceSelector": {
                                            "matchLabels": {
                                                NAMESPACE_LABEL: spec.target_namespace,
                                            }
                                        },
                                        "podSelector": {
                                            "matchLabels": {
                                                "app.kubernetes.io/managed-by": "faraday-compute",
                                            }
                                        },
                                    }
                                ],
                                "ports": [{"port": 8000, "protocol": "TCP"}],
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
                                    {"port": 53, "protocol": "UDP"},
                                    {"port": 53, "protocol": "TCP"},
                                ],
                            },
                        ],
                    },
                ),
            ]
        )
        documents.append(
            obj(
                "batch/v1",
                "Job",
                spec.name,
                spec={
                    "activeDeadlineSeconds": spec.timeout_seconds,
                    "ttlSecondsAfterFinished": spec.cleanup_after_seconds,
                    "backoffLimit": 0,
                    "template": {"metadata": {"labels": labels}, "spec": pod},
                },
            )
        )
    elif isinstance(spec, TrainingSpec):
        pod.update(
            {
                "restartPolicy": "Never",
                "nodeSelector": {POOL: "training"},
                "tolerations": [
                    {"key": POOL, "operator": "Equal", "value": "training", "effect": "NoSchedule"}
                ],
            }
        )
        mounts = [
            ("weights", spec.base_model_pvc, "/models", True),
            ("dataset", spec.dataset_pvc, "/datasets", True),
            ("output", spec.output_pvc, "/outputs", False),
        ]
        if spec.method == "grpo":
            mounts.append(("reward", spec.reward_model_pvc, "/rewards", True))
        for name, claim, mount, readonly in mounts:
            pod["volumes"].append(
                {
                    "name": name,
                    "persistentVolumeClaim": {
                        "claimName": claim,
                        "readOnly": readonly,
                    },
                }
            )
            container["volumeMounts"].append(
                {"name": name, "mountPath": mount, "readOnly": readonly}
            )
        pod["volumes"].append({"name": "config", "configMap": {"name": "training-config"}})
        container["volumeMounts"].append(
            {"name": "config", "mountPath": "/runner", "readOnly": True}
        )
        container["command"] = ["python", "-m", "faraday_compute.training"]
        container["args"] = ["--config", "/runner/training.json"]
        for key, value in {
            "HF_HOME": "/tmp/huggingface",
            "HF_HUB_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "DO_NOT_TRACK": "1",
        }.items():
            container["env"].append({"name": key, "value": value})
        config = {**spec.model_dump(), "output_path": f"/outputs/{plan_id}"}
        if spec.base_model_sha256:
            config["artifact_binding"] = binding_for(plan_id, spec.model_dump()).model_dump()
        documents.extend(
            [
                obj(
                    "v1",
                    "ConfigMap",
                    "training-config",
                    immutable=True,
                    data={"training.json": json.dumps(config, indent=2)},
                ),
                obj(
                    "batch/v1",
                    "Job",
                    spec.name,
                    spec={
                        "activeDeadlineSeconds": spec.timeout_seconds,
                        "ttlSecondsAfterFinished": spec.cleanup_after_seconds,
                        "backoffLimit": 0,
                        "template": {"metadata": {"labels": labels}, "spec": pod},
                    },
                ),
            ]
        )
    else:
        pod.update(
            {
                "nodeSelector": {POOL: "inference"},
                "tolerations": [
                    {"key": POOL, "operator": "Equal", "value": "inference", "effect": "NoSchedule"}
                ],
            }
        )
        pod["volumes"].extend(
            [
                {
                    "name": "weights",
                    "persistentVolumeClaim": {
                        "claimName": spec.model_pvc,
                        "readOnly": True,
                    },
                },
                {"name": "shm", "emptyDir": {"medium": "Memory", "sizeLimit": "1Gi"}},
            ]
        )
        container["volumeMounts"].extend(
            [
                {"name": "weights", "mountPath": "/models", "readOnly": True},
                {"name": "shm", "mountPath": "/dev/shm"},
            ]
        )
        container["env"].extend(
            [
                {"name": "HF_HUB_OFFLINE", "value": "1"},
                {"name": "TRANSFORMERS_OFFLINE", "value": "1"},
                {"name": "VLLM_NO_USAGE_STATS", "value": "1"},
                {"name": "DO_NOT_TRACK", "value": "1"},
                {"name": "HF_HOME", "value": "/tmp/huggingface"},
                {"name": "VLLM_CACHE_ROOT", "value": "/tmp/vllm"},
                {
                    "name": "VLLM_API_KEY",
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": spec.api_key_secret,
                            "key": "api-key",
                        }
                    },
                },
            ]
        )
        container.update(
            {
                "command": ["python3", "-m", "vllm.entrypoints.openai.api_server"],
                "args": [
                    "--model",
                    spec.model_path,
                    "--served-model-name",
                    spec.served_model_name,
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "8000",
                    "--tensor-parallel-size",
                    str(spec.gpu_count),
                    "--max-model-len",
                    str(spec.max_model_len),
                ]
                + (
                    ["--enable-auto-tool-choice", "--tool-call-parser", spec.tool_call_parser]
                    if spec.tool_call_parser
                    else []
                ),
                "ports": [{"name": "http", "containerPort": 8000}],
                "startupProbe": {
                    "httpGet": {"path": "/health", "port": "http"},
                    "periodSeconds": 10,
                    "failureThreshold": 180,
                },
                "readinessProbe": {
                    "httpGet": {"path": "/health", "port": "http"},
                    "periodSeconds": 10,
                },
            }
        )
        documents.extend(
            [
                obj(
                    "networking.k8s.io/v1",
                    "NetworkPolicy",
                    "inference-clients",
                    spec={
                        "podSelector": {"matchLabels": {LABEL: plan_id}},
                        "policyTypes": ["Ingress"],
                        "ingress": [
                            {
                                "from": [
                                    {
                                        "namespaceSelector": {
                                            "matchLabels": {
                                                "faraday.compute/inference-client": spec.tenant,
                                            }
                                        },
                                        "podSelector": {
                                            "matchLabels": {
                                                "faraday.compute/inference-client": "true"
                                            }
                                        },
                                    }
                                ],
                                "ports": [{"protocol": "TCP", "port": 8000}],
                            }
                        ],
                    },
                ),
                obj(
                    "apps/v1",
                    "Deployment",
                    spec.name,
                    spec={
                        "replicas": 1,
                        "strategy": {"type": "Recreate"},
                        "selector": {"matchLabels": {LABEL: plan_id}},
                        "template": {"metadata": {"labels": labels}, "spec": pod},
                    },
                ),
                obj(
                    "v1",
                    "Service",
                    spec.name,
                    spec={
                        "type": "ClusterIP",
                        "selector": {LABEL: plan_id},
                        "ports": [{"port": 8000, "targetPort": "http", "name": "http"}],
                    },
                ),
            ]
        )
    return documents
