"""Reusable private-cluster setup, read-only diagnostics and storage preparation."""

import json

from pydantic import Field

from .config import Settings
from .kubernetes import ClusterError, Kubernetes
from .models import Image, KubeName, Slug, StrictModel, TrainingSpec, spec_adapter
from .portable_runtime import content_digest
from .render import LABEL, POOL
from .store import Conflict, Store, now


class ClusterProfile(StrictModel):
    name: Slug
    storage_class: KubeName
    training_image: Image | None = None
    evaluation_image: Image | None = None
    serving_image: Image | None = None
    weights_gib: int = Field(default=100, ge=1, le=16384)
    dataset_gib: int = Field(default=10, ge=1, le=16384)
    output_gib: int = Field(default=100, ge=1, le=16384)


class ClusterSetup:
    def __init__(self, settings: Settings):
        self.settings, self.store = settings, Store(settings.data_dir)
        with self.store.connection() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS cluster_profiles ("
                "id TEXT PRIMARY KEY, tenant TEXT NOT NULL, body TEXT NOT NULL)"
            )

    def save(self, spec: ClusterProfile) -> dict:
        if not self.settings.context:
            raise ValueError("Set FARADAY_KUBE_CONTEXT before saving a compute setup")
        content = {
            "tenant": self.settings.tenant,
            "context": self.settings.context,
            **spec.model_dump(mode="json"),
        }
        digest = content_digest(content)
        record = {
            "id": digest,
            "created_at": now(),
            "content": content,
            "qualification": "not_verified",
        }
        with self.store.connection() as db:
            db.execute(
                "INSERT OR IGNORE INTO cluster_profiles VALUES (?, ?, ?)",
                (digest, self.settings.tenant, json.dumps(record)),
            )
        return self.get(digest)

    def get(self, identifier: str) -> dict:
        with self.store.connection() as db:
            row = db.execute(
                "SELECT body FROM cluster_profiles WHERE id=? AND tenant=?",
                (identifier, self.settings.tenant),
            ).fetchone()
        if not row:
            raise KeyError(identifier)
        record = json.loads(row["body"])
        if record["id"] != identifier or content_digest(record["content"]) != identifier:
            raise Conflict("Compute setup integrity check failed")
        return record

    def list(self) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT id FROM cluster_profiles WHERE tenant=? ORDER BY rowid DESC LIMIT 100",
                (self.settings.tenant,),
            ).fetchall()
        return [self.get(row["id"]) for row in rows]

    def prepare(self, plan: dict, profile_id: str) -> dict:
        profile = self.get(profile_id)
        content = profile["content"]
        if (
            plan["spec"]["tenant"] != self.settings.tenant
            or content["context"] != plan["target_context"]
        ):
            raise Conflict("Compute setup and plan must have the same tenant and cluster context")
        if content["context"] != self.settings.context:
            raise Conflict("Cluster context changed; save a new compute setup")
        spec = spec_adapter.validate_python(plan["spec"])
        claims = {}
        if spec.kind == "model":
            claims[spec.model_pvc] = content["weights_gib"]
        elif spec.kind == "evaluation":
            claims[spec.dataset_pvc] = content["dataset_gib"]
        else:
            claims = {
                spec.base_model_pvc: content["weights_gib"],
                spec.dataset_pvc: content["dataset_gib"],
                spec.output_pvc: content["output_gib"],
            }
            if isinstance(spec, TrainingSpec) and spec.method == "grpo":
                claims[spec.reward_model_pvc] = content["weights_gib"]
            expected_count = 4 if spec.method == "grpo" else 3
            if len(claims) != expected_count:
                raise ValueError("Preparation requires separate input, output and reward volumes")
        resources = [
            item
            for item in plan["manifests"]
            if item["kind"] not in ("Job", "Deployment", "Service")
        ]
        for name, size in claims.items():
            resources.append(
                {
                    "apiVersion": "v1",
                    "kind": "PersistentVolumeClaim",
                    "metadata": {
                        "name": name,
                        "namespace": plan["namespace"],
                        "labels": {
                            LABEL: plan["id"],
                            "faraday.compute/tenant": self.settings.tenant,
                        },
                    },
                    "spec": {
                        "accessModes": ["ReadWriteOnce"],
                        "storageClassName": content["storage_class"],
                        "resources": {"requests": {"storage": f"{size}Gi"}},
                    },
                }
            )
        return {
            "plan_id": plan["id"],
            "plan_digest": plan["digest"],
            "profile_id": profile_id,
            "context": content["context"],
            "namespace": plan["namespace"],
            "resources": resources,
            "digest": content_digest(resources),
            "workload_started": False,
            "cluster_changed": False,
            "next_steps": [
                "Review and apply these resources using the recorded cluster context.",
                "Populate the input volumes and verify file hashes. Empty PVCs are not ready.",
                "Supply the inference Secret for serving or evaluation. No secret is generated.",
                "Test CNI isolation, review the plan digest, then approve and submit.",
            ],
        }


def check_cluster(settings: Settings, driver: Kubernetes | None = None) -> dict:
    """Read a small inventory. Never changes context, resources, permissions or write gates."""
    checks = []
    driver = driver or Kubernetes(settings)
    if not settings.context:
        checks.append(
            {
                "name": "context",
                "status": "missing",
                "detail": "Set FARADAY_KUBE_CONTEXT on the operator host.",
            }
        )
    else:
        for kind in ("nodes", "storageclasses"):
            try:
                body = json.loads(driver.run("get", kind, "-o", "json"))
                if kind == "nodes":
                    nodes = [
                        n
                        for n in body.get("items", [])
                        if not n.get("spec", {}).get("unschedulable")
                        and any(
                            c.get("type") == "Ready" and c.get("status") == "True"
                            for c in n.get("status", {}).get("conditions", [])
                        )
                    ]
                    for pool in ("training", "inference", "evaluation"):
                        matched = [
                            n
                            for n in nodes
                            if n.get("metadata", {}).get("labels", {}).get(POOL) == pool
                        ]
                        gpu = sum(
                            int(n.get("status", {}).get("allocatable", {}).get("nvidia.com/gpu", 0))
                            for n in matched
                        )
                        available = bool(matched) and (pool == "evaluation" or gpu > 0)
                        checks.append(
                            {
                                "name": pool + "_pool",
                                "status": "observed" if available else "missing",
                                "ready_nodes": len(matched),
                                "allocatable_gpus": gpu,
                                "detail": "Allocatable capacity is not free capacity or model fit.",
                            }
                        )
                else:
                    classes = [
                        {
                            "name": c["metadata"]["name"],
                            "binding": c.get("volumeBindingMode", "Immediate"),
                            "reclaim": c.get("reclaimPolicy", "Delete"),
                        }
                        for c in body.get("items", [])
                    ]
                    checks.append(
                        {
                            "name": "storage",
                            "status": "observed" if classes else "missing",
                            "classes": classes,
                            "detail": "Input PVCs must be populated and Bound before submission.",
                        }
                    )
            except (ClusterError, ValueError, KeyError, TypeError):
                checks.append(
                    {
                        "name": kind,
                        "status": "unavailable",
                        "detail": "Read failed. Check context, private API access and permissions.",
                    }
                )
    checks.append(
        {
            "name": "network_isolation",
            "status": "operator_attested" if settings.network_policy_verified else "not_verified",
            "detail": "Run CNI isolation tests in the target cluster; inventory is not proof.",
        }
    )
    return {
        "context": settings.context or None,
        "observed_at": now(),
        "checks": checks,
        "cluster_changed": False,
        "private_deployment_qualified": False,
        "remaining": [
            "Private API/network reachability",
            "Storage encryption and retention",
            "CNI denial of cross-tenant, internet and metadata traffic",
            "Model artifacts, GPU memory fit, TLS and restore drill",
        ],
    }
