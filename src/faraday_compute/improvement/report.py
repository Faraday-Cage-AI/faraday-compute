"""Derived scoring evidence. Keep approval plans and saved runs byte-for-byte intact."""

from .contracts import Run


def report(run: Run) -> dict:
    """Explain a failed accuracy gate without exposing cases or changing the verdict."""
    data = run.model_dump(mode="json")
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
