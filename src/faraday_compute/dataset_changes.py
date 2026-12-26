"""Pair saved models on measured tasks and repetitions, including across runs."""

from collections import Counter
from decimal import Decimal

from .dataset_history import _summary
from .store import Conflict


def _trials(report, endpoint, score):
    if not score["complete"] or score["pass_rate"] is None:
        raise Conflict("Choose two models with complete scores.")
    plan = report["plan"]
    harbor = plan["execution_contract"]["engine"] == "harbor"
    trials = {}
    for case in report["cases"]:
        if case["model"] != endpoint or case.get("phase") != "measured":
            continue
        key = case["task_id"], case["repetition"]
        if (
            key in trials
            or case["passed"] is not (case["status"] == "passed")
            or (harbor and case.get("harbor_verified") is not True)
        ):
            raise Conflict("Task evidence could not be verified.")
        trials[key] = case["status"]
    if len(trials) != score["planned_cases"] or not trials:
        raise Conflict("Task counts do not match the saved schedule.")
    return trials


def _metrics(before, after):
    """Signed candidate minus baseline. Only use settled charges from the report snapshot."""
    result = {}
    charges = ["recorded_usd", "usd_per_correct"]
    if before["warmup_trials"]:
        charges.extend(("warmup_usd", "measured_usd", "measured_usd_per_correct"))
    for key in ("pass_rate", "p50_ms", "p95_ms", "tokens", *charges):
        left, right = before[key], after[key]
        delta = None
        if left is not None and right is not None:
            if key == "pass_rate":
                delta = (after["passed"] - before["passed"]) / before["planned_cases"]
            elif key in charges:
                delta = format(Decimal(right) - Decimal(left), "f")
            elif key == "tokens":
                delta = right - left
            else:
                delta = float(Decimal(str(right)) - Decimal(str(left)))
        result[key] = {"baseline": left, "candidate": right, "delta": delta}
    return result


def _scores(service, dataset_id, selections):
    """Read each run once in one ledger snapshot. Keep only the selected evidence."""
    scores = {}
    group = None
    with service.store.connection() as db:
        db.execute("BEGIN")
        dataset = service.artifacts.metadata("datasets", dataset_id)
        service.eligibility.require(dataset, db)
        for key in dict.fromkeys(run for run, _ in selections):
            row = db.execute(
                "SELECT environment_id FROM environment_dataset_runs "
                "WHERE dataset_id=? AND run_id=?",
                (dataset_id, key),
            ).fetchone()
            if not row:
                raise KeyError(dataset_id)
            manifest = service.artifacts.metadata("environments", row[0])
            if manifest.get("dataset_id") != dataset_id:
                raise KeyError(dataset_id)
            service.eligibility.require(manifest, db)
            report = service.report(key, db)
            if report["plan"]["environment_id"] != row[0] or report["id"] != key:
                raise KeyError(dataset_id)
            summary = _summary(service, report, manifest)
            if not summary["comparison_group"] or summary["original_prompt_only"]:
                raise Conflict("Choose verified runs with a fixed prompt.")
            if group is None:
                group = summary["comparison_group"]
            elif summary["comparison_group"] != group:
                raise Conflict("Choose the same task set, grader and run settings.")
            for score in summary["rows"]:
                selection = key, score["endpoint"]
                if selection in selections:
                    scores[selection] = _trials(report, selection[1], score), score
    if len(scores) != len(selections):
        raise Conflict("Choose a model from its saved report.")
    return group, scores


def _pair(before, after, *, details):
    if before.keys() != after.keys():
        raise Conflict("These runs do not share the same measured tasks.")
    labels = {
        (False, True): "fixed",
        (True, False): "regressed",
        (False, False): "both_missed",
        (True, True): "both_passed",
    }
    counts = Counter(dict.fromkeys(labels.values(), 0))
    items = []
    for key, left in sorted(before.items()):
        right = after[key]
        category = labels[left == "passed", right == "passed"]
        counts[category] += 1
        if details and category != "both_passed":
            items.append(
                {
                    "task_id": key[0],
                    "repetition": key[1],
                    "category": category,
                    "before": left,
                    "after": right,
                }
            )
    return dict(counts), items


def compare_saved(service, dataset_id, run_id, baseline, candidates, *, details=False):
    """Never join by row order, mutable model label, task text or client-supplied group."""
    reference = run_id, baseline
    selections = dict.fromkeys([reference, *candidates])
    if not candidates or len(selections) != len(candidates) + 1:
        raise Conflict("Choose distinct model and run pairs.")
    group, scores = _scores(service, dataset_id, selections)
    before, left = scores[reference]
    common = {
        "dataset_id": dataset_id,
        "comparison_group": group,
        "run_id": run_id,
        "baseline": baseline,
        "warmup_trials_per_model": left["warmup_trials"],
        "baseline_requests_per_minute": left["requests_per_minute"],
        "cost_scope": "recorded_model_charges",
        "includes_full_operating_cost": False,
        "provider_verified": False,
        "trials": len(before),
        "unique_tasks": len({task for task, _ in before}),
        "model_requests_made": 0,
    }
    rows = []
    for key in candidates:
        after, right = scores[key]
        counts, items = _pair(before, after, details=details)
        row = {
            "candidate_run_id": key[0],
            "candidate": key[1],
            "counts": counts,
            "metrics": _metrics(left, right),
            "candidate_requests_per_minute": right["requests_per_minute"],
        }
        if details:
            row["items"] = items
        rows.append(row)
    return {**common, "rows": rows}


def changes(service, dataset_id, run_id, baseline, candidate_run_id, candidate):
    result = compare_saved(
        service, dataset_id, run_id, baseline, [(candidate_run_id, candidate)], details=True
    )
    (row,) = result.pop("rows")
    return {**result, **row}
