"""Read saved comparison evidence for one immutable dataset, without resolving live endpoints."""

from .source_data import encode, sha


def _group(plan, manifest):
    """Two labels can match even when their questions, runtime or grading rules differ."""
    spec = plan["spec"]
    batches = plan.get("batches", [])
    contract = plan.get("protocol_contract", {})
    if not batches or not contract.get("runtime_sha256") or not plan.get("execution_contract"):
        return None
    schedule = [
        sorted(
            (b["phase"], b["repetition"], task)
            for b in batches
            if b["model"] == name and b["phase"] != "candidate"
            for task in b["task_ids"]
        )
        for name in spec["models"]
    ]
    if not schedule[0] or any(tasks != schedule[0] for tasks in schedule[1:]):
        return None
    return sha(
        encode(
            {
                "dataset": manifest["dataset_id"],
                "environment": manifest["id"],
                "split": spec["split"],
                "trials": schedule[0],
                "metric": manifest["metric"],
                "protocol": contract,
                "engine": plan["execution_contract"],
                "criteria": plan.get("evaluation_policy", {}).get("criteria"),
                "settings": {
                    key: spec.get(key)
                    for key in (
                        "concurrency",
                        "seed",
                        "deadline_seconds",
                        "task_deadline_ms",
                        "prompt_search",
                    )
                },
            }
        )
    )


def _row(report, row):
    model = row["model"]
    contract = report["plan"].get("model_contracts", {}).get(model, {})
    costs = row["model_cost"]
    usage = [
        (e.get("usage") or {}).get("total_tokens")
        for e in report["request_evidence"]
        if e["endpoint"] == model
        and (not report["plan"]["spec"].get("prompt_search") or e["batch_id"] == 0)
        and e["status"] != "blocked"
    ]
    tokens = (
        sum(usage)
        if usage
        and report["comparison_metrics"]["attribution_known"]
        and all(type(value) is int and value >= 0 for value in usage)
        else None
    )
    return {
        "endpoint": model,
        "model": contract.get("model"),
        "revision": contract.get("model_revision"),
        "provider": contract.get("provider"),
        **{
            k: row[k]
            for k in (
                "planned_cases",
                "completed_cases",
                "passed",
                "complete",
                "pass_rate",
                "request_failures",
                "coverage_gaps",
                "warmup_trials",
            )
        },
        "p50_ms": row["rollout_ms"]["p50"],
        "p95_ms": row["rollout_ms"]["p95"],
        "tokens": tokens,
        "held_usd": costs["held_usd"],
        "recorded_usd": costs["recorded_charges_usd"] if costs["complete"] else None,
        "usd_per_correct": costs["usd_per_passed_task"],
        "estimated_tokens_usd": row["token_estimate"]["total_usd"],
        "charge_complete": costs["complete"],
    }


def _summary(service, report, manifest):
    plan = report["plan"]
    spec = plan["spec"]
    group = None
    if plan.get("approval_digest") and plan["approval_digest"] == service.approval_digest(plan):
        group = _group(plan, manifest)
    return {
        "id": report["id"],
        "created_at": report["created_at"],
        "status": (report.get("execution") or {}).get("state") or report["status"],
        "environment_id": manifest["id"],
        "comparison_group": group,
        "split": spec["split"],
        "split_size": manifest["counts"][spec["split"]],
        "unique_tasks": plan.get("unique_tasks_per_model"),
        "repetitions": spec.get("repetitions", 1),
        "protocol": spec["protocol"],
        "metric": manifest["metric"],
        "grader": plan.get("protocol_contract", {}).get("runtime_sha256"),
        "original_prompt_only": bool(spec.get("prompt_search")),
        "rows": [_row(report, row) for row in report["comparison_metrics"]["rows"]],
    }


def register(db, run_id, plan):
    """Index the first write only. Updating a report must not move it to the first page."""
    if plan.get("dataset_id"):
        db.execute(
            "INSERT OR IGNORE INTO environment_dataset_runs VALUES (?,?,?)",
            (run_id, plan["dataset_id"], plan["environment_id"]),
        )


def initialize(service, db):
    """Older plans lack a dataset ID. Resolve each original manifest just once at upgrade."""
    exists = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='environment_dataset_runs'"
    if db.execute(exists).fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    if db.execute(exists).fetchone():
        return
    db.execute(
        "CREATE TABLE environment_dataset_runs "
        "(run_id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL, environment_id TEXT NOT NULL)"
    )
    db.execute("CREATE INDEX dataset_runs_by_dataset ON environment_dataset_runs(dataset_id)")
    datasets = {}
    for run, env in db.execute(
        "SELECT id, json_extract(body, '$.plan.environment_id') "
        "FROM environment_benchmarks ORDER BY rowid"
    ):
        if env not in datasets:
            try:
                datasets[env] = service.artifacts.metadata("environments", env).get("dataset_id")
            except (OSError, ValueError, TypeError, KeyError):
                # A missing copy cannot be attributed to a dataset by name.
                datasets[env] = None
        register(db, run, {"dataset_id": datasets[env], "environment_id": env})


def history(service, dataset_id, offset, limit):
    """Read and revalidate only the manifests on this page. The index never grants access."""
    artifacts = service.artifacts
    dataset = artifacts.metadata("datasets", dataset_id)
    matches, items = {}, []
    with service.store.connection() as db:
        db.execute("BEGIN")
        service.eligibility.require(dataset, db)
        records = db.execute(
            "SELECT run_id, environment_id FROM environment_dataset_runs "
            "WHERE dataset_id=? ORDER BY rowid DESC LIMIT ? OFFSET ?",
            (dataset_id, limit + 1, offset),
        ).fetchall()
        for run, env in records[:limit]:
            if env not in matches:
                manifest = artifacts.metadata("environments", env)
                if manifest.get("dataset_id") != dataset_id:
                    raise KeyError(dataset_id)
                service.eligibility.require(manifest, db)
                matches[env] = manifest
            report = service.report(run, db)
            if report["plan"]["environment_id"] != env or report["id"] != run:
                raise KeyError(dataset_id)
            items.append(_summary(service, report, matches[env]))
    return {
        "dataset_id": dataset_id,
        "items": items,
        "next_offset": offset + limit if len(records) > limit else None,
        "model_requests_made": 0,
    }
