"""Read-only advice based on a saved verdict. Never authorize a replacement run."""

from collections import Counter

from .contracts import Run
from .search import neighbors


def _smaller_step(run, number):
    """Offer an untried, single-variable comparison, never a runnable approval."""
    origin = next((t.settings for t in run.history if t.number == number), None)
    if not origin:
        return None
    for candidate in neighbors(run.plan, origin):
        if candidate.learning_rate < origin.learning_rate and all(
            candidate != trial.settings for trial in run.history
        ):
            return {
                "parameter": "learning_rate",
                "from": origin.learning_rate,
                "to": candidate.learning_rate,
            }
    return None


def _next_change(reason, losses):
    if reason == "regression":
        if losses:
            pattern = Counter(loss.reason for loss in losses).most_common(1)[0][0]
            if pattern in {"wrong_tool", "extra_tool", "incomplete_tools"}:
                return "Add examples of the correct tool sequence at the missed step."
            if pattern == "wrong_arguments":
                return "Add reviewed examples that contrast the missed tool arguments."
            if pattern == "invalid_action":
                return "Check the action schema and add examples that follow it."
            if pattern == "truncated":
                return "Check the completion limit on a separate development example."
            if pattern == "preference":
                return "Verify the ranking of independent preference pairs."
        return (
            "Keep the prior checkpoint. Add new examples of the lost behavior from training data."
        )
    return {
        "no_gain": "Review shared misses and add independent examples where the labels differ.",
        "no_reward_signal": "Check for varied rewards within a rollout group.",
        "required_miss": "Add a separate training example for the failed requirement.",
        "too_slow": "Try a smaller model with the same latency limit and evaluation split.",
        "below_target": "Review missed decisions and add independent examples for rare labels.",
        "timeout": "Reduce steps per trial before reviewing a new plan with the same time limit.",
        "worker_error": "Check the worker logs and storage before preparing a new plan.",
        "source_changed": "Reopen the draft and verify the current source and model revisions.",
        "model_error": "Check the model files and context length before another fit.",
        "perfect": "Keep the baseline and prepare a harder independent development split.",
    }.get(reason, "Review development coverage before proposing another run.")


def diagnosis(run: Run, compute_usd):
    """Explain the decisive gate, not the highest aggregate or the last rejected trial."""
    plan = run.plan
    if run.state in {"running", "recommended"} or run.phase != "finished":
        return None
    if run.state in {"timed_out", "failed"}:
        reason = run.stop
        stage, trial, losses = "worker", None, None
    elif run.confirmation:
        evidence = run.confirmation
        reason = evidence.decision
        stage, trial, losses = "confirmation", evidence.challenger, evidence.losses
    else:
        stage = "search"
        if run.stop == "below_target":
            row = next((r for r in reversed(run.history) if r.decision == "improved"), None)
            reason = "below_target"
        else:
            row = next(
                (r for r in reversed(run.history) if r.decision not in {"improved", "baseline"}),
                None,
            )
            reason = row.decision if row else run.stop
        trial, losses = (row.number, row.losses) if row else (None, None)
    if not reason:
        return None
    proposal = _next_change(reason, losses)
    if reason == "no_gain" and plan.min_latency_reduction_pct:
        proposal = (
            f"Keep the earlier checkpoint. A tie needs at least {plan.min_latency_reduction_pct}% "
            "lower p95 and total evaluation time without losing any correct answer."
        )
    change = _smaller_step(run, trial) if reason == "regression" else None
    if reason == "worker_error" and plan.aws:
        proposal = "Verify the SageMaker job and its charges before preparing a new plan."
    if (
        plan.aws
        and plan.aws.hourly_usd
        and plan.aws.hourly_usd * plan.aws.runtime_seconds * 100 > plan.aws.hold_cents * 3600
    ):
        budget = (
            "Review pricing first. The maximum runtime at the recorded rate exceeds the prior hold."
        )
    elif plan.aws:
        budget = "Review a new quote before another job. The previous hold only covers this run."
    else:
        budget = "Local worker costs are unmetered."
    return {
        "stage": stage,
        "reason": reason,
        "trial": trial,
        "proposal": proposal,
        "suggested_change": change,
        "stop_rule": (
            f"Stop at {plan.trials} trials, {plan.patience} without a gain or "
            f"{plan.timeout_seconds} seconds, whichever comes first. Reject any lost pass."
        ),
        "spend": {
            "basis": "same_billable_time" if compute_usd is not None else "unavailable",
            "estimate_usd": compute_usd,
            "previous_hold_cents": plan.aws.hold_cents if plan.aws else None,
            "note": budget,
        },
    }
