"""Descriptive paired outcomes for two saved models, including across different runs."""

from collections import Counter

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


def changes(service, dataset_id, run_id, baseline, candidate_run_id, candidate):
    """Never join by row order, mutable endpoint label, task text, or a client-supplied group."""
    if (run_id, baseline) == (candidate_run_id, candidate):
        raise Conflict("Select a different model or run to compare.")
    reports = {}
    with service.store.connection() as db:
        db.execute("BEGIN")
        dataset = service.artifacts.metadata("datasets", dataset_id)
        service.eligibility.require(dataset, db)
        for key in dict.fromkeys((run_id, candidate_run_id)):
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
            reports[key] = report, summary
    group = reports[run_id][1]["comparison_group"]
    if reports[candidate_run_id][1]["comparison_group"] != group:
        raise Conflict("Choose the same task set, grader and run settings.")

    def select(key, model):
        report, summary = reports[key]
        score = next((r for r in summary["rows"] if r["endpoint"] == model), None)
        if not score:
            raise Conflict("Choose a model from its saved report.")
        return _trials(report, model, score)

    before, after = select(run_id, baseline), select(candidate_run_id, candidate)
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
        if category != "both_passed":
            items.append(
                {
                    "task_id": key[0],
                    "repetition": key[1],
                    "category": category,
                    "before": left,
                    "after": right,
                }
            )
    return {
        "dataset_id": dataset_id,
        "comparison_group": group,
        "run_id": run_id,
        "baseline": baseline,
        "candidate_run_id": candidate_run_id,
        "candidate": candidate,
        "counts": dict(counts),
        "trials": len(before),
        "unique_tasks": len({task for task, _ in before}),
        "items": items,
        "model_requests_made": 0,
    }
