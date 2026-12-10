"""Read-only managed-compute diagnostics. A successful check is not GPU qualification."""

import json
import os
import re

from .kubernetes import ClusterError, Kubernetes
from .managed_kube import matches_contract
from .managed_setup import TENANT, prepare_managed_aws
from .model_snapshot import inspect_model, plain_path
from .render import POOL


def check_managed_aws(settings, profile, setup, *, driver=None, verify_models=False):
    bundle = prepare_managed_aws(profile, setup)
    compute = profile.compute
    driver = driver or Kubernetes(settings)
    checks = []

    def record(name, status, detail, **evidence):
        checks.append({"name": name, "status": status, "detail": detail, **evidence})

    def read(*args):
        # Never echo kubectl stderr, kubeconfig, tokens, URLs or arbitrary server responses.
        return json.loads(driver.run(*args, "-o", "json"))

    def report():
        return {
            "context": compute.context,
            "setup_digest": bundle["digest"],
            "checks": checks,
            "checks_passed": all(c["status"] == "observed" for c in checks),
            "blocked": any(c["status"] == "blocked" for c in checks),
            "cluster_changed": False,
            "workload_started": False,
            "cloud_run_qualified": False,
            "next_steps": bundle["next_steps"],
        }

    if settings.context != compute.context or settings.tenant != profile.tenant:
        record("context", "blocked", "Select this profile's explicit cluster context and tenant.")
        return report()
    record("context", "observed", "Operator context and tenant match the reviewed profile.")
    try:
        versions = read("version")
        parsed = []
        for key in ("clientVersion", "serverVersion"):
            match = re.match(r"^v(\d+)\.(\d+)\.", versions[key]["gitVersion"])
            if not match:
                raise ValueError("Version not recognized")
            parsed.append(tuple(map(int, match.groups())))
        compatible = parsed[0][0] == parsed[1][0] and abs(parsed[0][1] - parsed[1][1]) <= 1
        record(
            "kubernetes_client",
            "observed" if compatible else "blocked",
            "Client must be within one minor version of the API server.",
            client_minor=".".join(map(str, parsed[0])),
            server_minor=".".join(map(str, parsed[1])),
        )
    except (ClusterError, OSError, ValueError, KeyError, TypeError):
        record(
            "kubernetes_client",
            "blocked",
            "Cannot read client/server versions. Check kubectl, projected identity and API egress.",
        )
        return report()

    try:
        namespace = read("get", "namespace", compute.namespace)
        if namespace["metadata"].get("labels", {}).get(TENANT) != profile.tenant:
            raise ValueError("Namespace ownership mismatch")
        record(
            "worker_namespace", "observed", "The dedicated worker namespace belongs to this tenant."
        )
    except (ClusterError, OSError, ValueError, KeyError, TypeError):
        record("worker_namespace", "blocked", "Create the reviewed tenant-owned worker namespace.")

    expected = {
        (r["kind"], r["metadata"].get("namespace"), r["metadata"]["name"]): r
        for r in bundle["resources"]
    }
    for storage in bundle["storage"]:
        name = "worker_storage" if storage["namespace"] == compute.namespace else "operator_storage"
        try:
            pvc = read("get", "pvc", storage["claim"], "-n", storage["namespace"])
            pv = read("get", "pv", storage["volume"])
            expected_pv = expected[("PersistentVolume", None, storage["volume"])]
            # PV.storageClassName is an optional string and the API may omit "".
            # PVC.storageClassName is a pointer: keep its explicit opt-out intact.
            if "storageClassName" not in pv.get("spec", {}):
                expected_pv["spec"].pop("storageClassName")
            if not (
                pvc.get("status", {}).get("phase") == "Bound"
                and pv.get("status", {}).get("phase") == "Bound"
                and matches_contract(
                    expected[("PersistentVolumeClaim", storage["namespace"], storage["claim"])], pvc
                )
                and matches_contract(expected_pv, pv)
                and pv["spec"]["claimRef"].get("uid") == pvc["metadata"].get("uid")
                and pvc["metadata"].get("uid")
            ):
                raise ValueError("Storage contract mismatch")
            record(
                name,
                "observed",
                "Bound namespace-local claim matches the reviewed shared EFS access point.",
            )
        except (ClusterError, OSError, ValueError, KeyError, TypeError):
            record(
                name,
                "blocked",
                "Bind this namespace's reviewed RWX claim and retained EFS volume; "
                "verify its identity.",
            )
    try:
        driver_info = read("get", "csidriver", "efs.csi.aws.com")
        if driver_info["metadata"]["name"] != "efs.csi.aws.com":
            raise ValueError("Driver identity mismatch")
        record(
            "efs_driver",
            "observed",
            "EFS CSI registration exists; this alone does not verify mount health or "
            "encryption at rest.",
        )
    except (ClusterError, OSError, ValueError, KeyError, TypeError):
        record(
            "efs_driver",
            "blocked",
            "Verify the existing EFS CSI driver registration and read permission.",
        )

    try:
        root = plain_path(compute.shared_root)
        state = settings.data_dir.resolve()
        if (
            not root.is_mount()
            or not root.is_dir()
            or not os.access(root, os.W_OK | os.X_OK)
            or root == state
            or root.is_relative_to(state)
            or state.is_relative_to(root)
        ):
            raise ValueError("Artifact mount is absent or overlaps state")
        record(
            "artifact_mount",
            "observed",
            "Separate artifact mount and write/search permissions observed; no files were written.",
        )
    except (OSError, ValueError):
        record(
            "artifact_mount",
            "blocked",
            "Run inside the operator with the shared artifact mount writable and SQLite "
            "on separate block storage.",
        )

    denied = []
    for resource in (
        "jobs.batch",
        "configmaps",
        "secrets",
        "services",
        "networkpolicies.networking.k8s.io",
    ):
        for verb in ("get", "create", "delete"):
            try:
                driver.run("auth", "can-i", verb, resource, "-n", compute.namespace, "--quiet")
            except (ClusterError, OSError):
                denied.append(f"{verb} {resource}")
    for verb in ("get", "list"):
        try:
            driver.run("auth", "can-i", verb, "pods", "-n", compute.namespace, "--quiet")
        except (ClusterError, OSError):
            denied.append(f"{verb} pods")
    record(
        "worker_permissions",
        "blocked" if denied else "observed",
        "Self-access checks only; no Jobs, Secrets or other resources were created.",
        missing_permissions=denied,
    )

    # No cluster-wide node permission is added to the controller for diagnostics.
    # An administrator can run this check too; unavailable inventory remains unknown.
    try:
        nodes = read(
            "get", "nodes", "-l", f"{POOL} in ({compute.training_pool},{compute.inference_pool})"
        )
        available = {}
        for pool in dict.fromkeys((compute.training_pool, compute.inference_pool)):
            available[pool] = sum(
                1
                for node in nodes["items"]
                if node.get("metadata", {}).get("labels", {}).get(POOL) == pool
                and node["metadata"]["labels"].get("kubernetes.io/arch") == compute.worker_arch
                and node["metadata"]["labels"].get("kubernetes.io/os") == "linux"
                and not node.get("spec", {}).get("unschedulable")
                and any(
                    c.get("type") == "Ready" and c.get("status") == "True"
                    for c in node.get("status", {}).get("conditions", [])
                )
                and int(node.get("status", {}).get("allocatable", {}).get("nvidia.com/gpu", 0))
                >= compute.gpu_count
                and all(
                    t.get("effect") not in {"NoSchedule", "NoExecute"}
                    or (
                        t.get("key") == POOL
                        and t.get("value") == pool
                        and t.get("effect") == "NoSchedule"
                    )
                    for t in node.get("spec", {}).get("taints", [])
                )
            )
        record(
            "gpu_pools",
            "observed" if all(available.values()) else "unverified",
            "Matching ready nodes are inventory, not free capacity, model fit or price. "
            "Qualify scale-from-zero separately.",
            matching_nodes=available,
        )
    except (ClusterError, OSError, ValueError, KeyError, TypeError):
        record(
            "gpu_pools",
            "unverified",
            "Node inventory unavailable. An operator must qualify the labeled GPU pools, "
            "taints and autoscaling.",
        )

    if verify_models:
        try:
            for model in profile.models:
                inspect_model(compute.shared_root / "models" / model.sha256, model.sha256)
            record(
                "model_files",
                "observed",
                "Local registered model files match their digests; GPU runtime and "
                "license approval remain separate.",
            )
        except (OSError, ValueError):
            record(
                "model_files",
                "blocked",
                "Preload the approved model snapshots at models/{sha256} on the shared mount.",
            )
    else:
        record(
            "model_files",
            "unverified",
            "Use --verify-models to hash the registered local snapshots. This reads all "
            "model bytes.",
        )
    record(
        "network_qualification",
        "observed"
        if (settings.network_policy_verified and compute.network_policy_verified)
        else "blocked",
        "Both network-isolation attestations are required; this command does not prove "
        "CNI enforcement.",
    )
    record(
        "write_gate",
        "observed" if settings.apply_enabled else "blocked",
        "Enable FARADAY_APPLY_ENABLED only after reviewed GPU, model, budget and "
        "lifecycle qualification.",
    )
    return report()
