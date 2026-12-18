import json
import subprocess
from typing import Any

import yaml

from .config import Settings
from .evaluator import valid_failure_counts
from .models import EvaluationSpec, ModelSpec, TrainingSpec, spec_adapter
from .render import LABEL, POOL


class ClusterError(RuntimeError):
    pass


class Kubernetes:
    """Uses the operator's explicit context. No implicit current-context fallback."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def run(self, *args: str, stdin: str | None = None) -> str:
        if not self.settings.context:
            raise ClusterError("Set FARADAY_KUBE_CONTEXT to an explicit customer cluster context")
        try:
            result = subprocess.run(
                ["kubectl", "--context", self.settings.context, "--request-timeout=20s", *args],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ClusterError(f"kubectl could not complete: {type(exc).__name__}") from exc
        if result.returncode:
            raise ClusterError(result.stderr.strip()[:1500] or "kubectl failed")
        return result.stdout

    def require_writes(self):
        if not self.settings.apply_enabled:
            raise ClusterError("Cluster writes disabled; set FARADAY_APPLY_ENABLED=true")

    def check_ownership(self, plan: dict) -> bool:
        raw = self.run("get", "namespace", plan["namespace"], "--ignore-not-found", "-o", "json")
        if not raw.strip():
            return False
        namespace = json.loads(raw)
        if namespace["metadata"].get("labels", {}).get(LABEL) != plan["id"]:
            raise ClusterError("Namespace is not owned by this plan; refusing to modify it")
        return True

    def preflight(self, plan: dict):
        self.require_writes()
        if not self.settings.network_policy_verified:
            raise ClusterError(
                "Verify CNI network-policy enforcement, then set "
                "FARADAY_NETWORK_POLICY_VERIFIED=true (operator attestation, not an automatic test)"
            )
        exists = self.check_ownership(plan)
        spec = spec_adapter.validate_python(plan["spec"])
        if not exists:
            raise ClusterError(
                "Prepare the plan foundation, PVC and API-key Secret first; "
                "see docs/customer-cluster.md"
            )
        claims = (
            [spec.model_pvc]
            if isinstance(spec, ModelSpec)
            else [spec.base_model_pvc, spec.dataset_pvc, spec.output_pvc]
            if isinstance(spec, TrainingSpec)
            else [spec.dataset_pvc]
        )
        if isinstance(spec, TrainingSpec) and spec.method == "grpo":
            claims.append(spec.reward_model_pvc)
        for claim in claims:
            pvc = json.loads(self.run("get", "pvc", claim, "-n", plan["namespace"], "-o", "json"))
            if pvc.get("status", {}).get("phase") != "Bound":
                raise ClusterError("PVC must be Bound and populated before applying")
        if not isinstance(spec, TrainingSpec):
            self.run("get", "secret", spec.api_key_secret, "-n", plan["namespace"], "-o", "name")
        if isinstance(spec, EvaluationSpec):
            target = json.loads(self.run("get", "namespace", spec.target_namespace, "-o", "json"))
            if target["metadata"].get("labels", {}).get("faraday.compute/tenant") != spec.tenant:
                raise ClusterError("Evaluation target must belong to this customer")
            self.run(
                "get", "service", spec.target_service, "-n", spec.target_namespace, "-o", "name"
            )
        pool = spec.kind if spec.kind != "model" else "inference"
        nodes = json.loads(self.run("get", "nodes", "-l", f"{POOL}={pool}", "-o", "json"))
        ready = [
            n
            for n in nodes.get("items", [])
            if not n.get("spec", {}).get("unschedulable")
            and any(
                c.get("type") == "Ready" and c.get("status") == "True"
                for c in n.get("status", {}).get("conditions", [])
            )
        ]
        if isinstance(spec, (ModelSpec, TrainingSpec)):
            ready = [
                n
                for n in ready
                if int(n["status"].get("allocatable", {}).get("nvidia.com/gpu", "0"))
                >= (spec.gpu_count if isinstance(spec, ModelSpec) else 1)
            ]
        if not ready:
            raise ClusterError(f"No Ready {pool} node with the required resources is visible")

    def apply(self, plan: dict):
        self.require_writes()
        self.run(
            "apply",
            "--server-side",
            "--field-manager=faraday-compute",
            "-f",
            "-",
            stdin=yaml.safe_dump_all(plan["manifests"], sort_keys=False),
        )

    def observe(self, plan: dict) -> dict[str, Any]:
        spec = spec_adapter.validate_python(plan["spec"])
        kind = "deployment" if isinstance(spec, ModelSpec) else "job"
        raw = self.run(
            "get", kind, spec.name, "-n", plan["namespace"], "--ignore-not-found", "-o", "json"
        )
        if not raw.strip():
            return {"phase": "absent", "detail": "Not found; a finished Job may have expired"}
        resource = json.loads(raw)
        if resource["metadata"].get("labels", {}).get(LABEL) != plan["id"]:
            raise ClusterError("Workload ownership does not match the plan")
        status = resource.get("status", {})
        if not isinstance(spec, ModelSpec):
            conditions = {
                c["type"] for c in status.get("conditions", []) if c.get("status") == "True"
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
        else:
            observed = status.get("observedGeneration", 0) >= resource["metadata"]["generation"]
            phase = "ready" if observed and status.get("availableReplicas", 0) >= 1 else "pending"
        return {"phase": phase, "kubernetes_status": status}

    def delete(self, plan: dict):
        self.require_writes()
        if self.check_ownership(plan):
            self.run("delete", "namespace", plan["namespace"], "--wait=false")

    def report(self, plan: dict) -> dict:
        if self.observe(plan)["phase"] not in ("succeeded", "failed"):
            raise ClusterError("Evaluation must finish before its report can be collected")
        raw = self.run(
            "logs",
            f"job/{plan['spec']['name']}",
            "-n",
            plan["namespace"],
            "--container=workload",
            "--tail=1",
            "--limit-bytes=65536",
        )
        try:
            report = json.loads(raw)
            expected = plan["spec"]
            for key, value in {
                "schema_version": 1,
                "model": expected["served_model_name"],
                "dataset_sha256": expected["dataset_sha256"],
                "metric": expected["metric"],
                "min_score": expected["min_score"],
            }.items():
                if report[key] != value:
                    raise ValueError("Report identity mismatch")
            total, passed, errors = report["total"], report["passed"], report["errors"]
            if any(type(n) is not int for n in (total, passed, errors)):
                raise ValueError("Invalid counts")
            if not 1 <= total <= expected["max_samples"] or not 0 <= passed + errors <= total:
                raise ValueError("Invalid counts")
            if "failure_counts" in report and not valid_failure_counts(report):
                raise ValueError("Invalid failure counts")
            if min(passed, errors) < 0 or report["score"] != passed / total:
                raise ValueError("Invalid score")
            if report["gate_passed"] != (passed / total >= expected["min_score"] and errors == 0):
                raise ValueError("Invalid gate result")
        except (ValueError, TypeError, KeyError) as exc:
            raise ClusterError("Job did not emit a valid evaluation report") from exc
        return report
