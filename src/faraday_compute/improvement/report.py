"""Derived scoring evidence. Keep approval plans and saved runs byte-for-byte intact."""

from .contracts import Run
from .diagnosis import diagnosis


def report(run: Run) -> dict:
    """Explain billing and accuracy gates without exposing cases or changing the verdict."""
    data = run.model_dump(mode="json")
    job = run.plan.aws
    if job and job.hourly_usd is not None and run.billable_seconds is not None:
        # Auto improve authorizes exactly one on-demand instance. A hold is not a rate.
        data["estimated_compute_usd"] = f"{job.hourly_usd * run.billable_seconds / 3600:.6f}"
    if suggestion := diagnosis(run, data.get("estimated_compute_usd")):
        data["diagnosis"] = suggestion
    if run.state != "kept" or run.phase != "finished" or not run.plan.min_accuracy_pct:
        return data
    if run.confirmation is not None:
        if run.confirmation.decision != "below_target":
            return data
        trial, score = run.confirmation.challenger, run.confirmation.candidate
        stage, count = "confirmation", run.plan.confirmation_count
    elif run.stop == "below_target":
        # The last accepted challenger is the leader. Rejected scores may be higher.
        leader = next((t for t in reversed(run.history) if t.decision == "improved"), None)
        if leader is None or leader.score is None:
            return data
        trial, score = leader.number, leader.score
        stage, count = "search", run.plan.search_count
    else:
        return data

    required = (count * run.plan.min_accuracy_pct + 99) // 100
    if score.total == count and score.correct < required:
        data["accuracy_gap"] = {
            "stage": stage,
            "trial": trial,
            "correct": score.correct,
            "total": count,
            "required": required,
            "short_by": required - score.correct,
            "unused_confirmation_cases": run.plan.confirmation_count if stage == "search" else 0,
        }
    return data
