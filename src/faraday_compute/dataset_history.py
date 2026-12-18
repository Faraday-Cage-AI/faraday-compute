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


def history(service, dataset_id, offset, limit):
    """Filter *before* pagination. Older reports have no dataset field in their plan."""
    artifacts = service.artifacts
    dataset = artifacts.metadata("datasets", dataset_id)
    matches, items, records = {}, [], []
    with service.store.connection() as db:
        db.execute("BEGIN")
        service.eligibility.require(dataset, db)
        for row in db.execute(
            "SELECT DISTINCT json_extract(body, '$.plan.environment_id') "
            "FROM environment_benchmarks"
        ):
            try:
                manifest = artifacts.metadata("environments", row[0])
            except (OSError, ValueError, TypeError, KeyError):
                # A missing copy cannot be attributed to a dataset by name.
                continue
            if manifest.get("dataset_id") == dataset_id:
                service.eligibility.require(manifest, db)
                matches[manifest["id"]] = manifest
        if matches:
            params = ",".join("?" for _ in matches)
            records = db.execute(
                "SELECT id, json_extract(body, '$.plan.environment_id') "
                "FROM environment_benchmarks "
                f"WHERE json_extract(body, '$.plan.environment_id') IN ({params}) "
                "ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (*matches, limit + 1, offset),
            ).fetchall()
            for run, env in records[:limit]:
                items.append(_summary(service, service.report(run, db), matches[env]))
    return {
        "dataset_id": dataset_id,
        "items": items,
        "next_offset": offset + limit if len(records) > limit else None,
        "model_requests_made": 0,
    }
