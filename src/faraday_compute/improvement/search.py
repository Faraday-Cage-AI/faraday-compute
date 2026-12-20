"""Bounded coordinate search. Restart each trial from identical immutable weights."""

from dataclasses import dataclass
from math import ceil
from statistics import median

from ..workflow_training import NoRewardSignalError
from .contracts import MAX_LOSSES, Confirmation, Knobs, LostCase, Run, Score, Trial


@dataclass(frozen=True)
class Measurement:
    passed: tuple[bool, ...]
    score: Score
    required: Score | None = None
    failures: tuple[LostCase, ...] = ()

    @classmethod
    def collect(cls, passed, times):
        if not times or len(times) != len(passed):
            raise ValueError("Score every case exactly once")
        return cls(
            tuple(passed),
            Score(
                correct=sum(passed),
                total=len(times),
                p50_ms=median(times),
                p95_ms=sorted(times)[ceil(0.95 * len(times)) - 1],
                elapsed_ms=sum(times),
            ),
        )


def gained(base: Score, candidate: Score, reduction: int | None):
    """A tie can win only on both clocks with the same paired successes."""
    if base.total != candidate.total:
        raise ValueError("Inconsistent comparison")
    if candidate.correct != base.correct:
        return candidate.correct > base.correct
    if not reduction or not base.correct:
        return False
    return all(
        before > 0 and after > 0 and after * 100 <= before * (100 - reduction)
        for before, after in (
            (base.p95_ms, candidate.p95_ms),
            (base.elapsed_ms, candidate.elapsed_ms),
        )
    )


def compare(reference, candidate, limit, reduction=None):
    regressions = sum(
        before and not after
        for before, after in zip(reference.passed, candidate.passed, strict=True)
    )
    if regressions:
        return "regression", regressions
    if not gained(reference.score, candidate.score, reduction):
        return "no_gain", 0
    if limit is not None and candidate.score.p95_ms > limit:
        return "too_slow", 0
    return "improved", 0


def lost_cases(plan, reference, candidate, regressions):
    if not regressions or plan.evidence_kind != "synthetic":
        return None
    failures = {f.position: f for f in candidate.failures}
    sample = []
    for i, (before, after) in enumerate(zip(reference.passed, candidate.passed, strict=True), 1):
        if before and not after:
            sample.append(failures.get(i) or LostCase(position=i, reason="lost_pass"))
            if len(sample) == MAX_LOSSES:
                break
    return sample


def neighbors(plan, center):
    # Alternate directions. After an improvement, restart from the new center.
    for factor in (2, 0.5, 4, 0.25, 8, 0.125):
        moves = [
            ("learning_rate", max(1e-7, min(0.01, center.learning_rate * factor))),
            ("lora_rank", max(1, min(plan.max_rank, round(center.lora_rank * factor)))),
        ]
        if plan.num_generations:
            moves.insert(1, ("kl_beta", min(1.0, center.kl_beta / factor)))
        for key, value in moves:
            if value != getattr(center, key):
                yield Knobs(**{**center.model_dump(), key: value})


def optimize(run: Run, runner, save):
    plan = run.plan
    first = 1 if plan.method == "reward" else 0
    leader, best = None, None
    center = plan.start
    tried, stalled = set(), 0

    def phase(name, number):
        run.phase, run.active_trial = name, number
        save(run)

    for number in range(first, plan.trials + 1):
        if best and all(best.passed) and plan.min_latency_reduction_pct is None:
            run.stop = "perfect"
            break
        if stalled >= plan.patience:
            run.stop = "patience"
            break
        info, settings = {}, None
        if number:
            options = [plan.start] if number == 1 else neighbors(plan, center)
            if number > 1 and best and all(best.passed) and plan.min_latency_reduction_pct:
                # With perfect accuracy try less adapter work before larger ranks.
                options = sorted(
                    options,
                    key=lambda option: (
                        option.lora_rank >= center.lora_rank,
                        abs(option.lora_rank - center.lora_rank),
                    ),
                )
            settings = next((item for item in options if item.model_dump_json() not in tried), None)
            if settings is None:
                run.stop = "exhausted"
                break
            tried.add(settings.model_dump_json())
            phase("training", number)
            try:
                info = runner.fit(number, settings)
            except NoRewardSignalError:
                run.history.append(
                    Trial(
                        number=number,
                        parent=leader,
                        settings=settings,
                        score=None,
                        decision="no_reward_signal",
                        training_seconds=runner.last_seconds,
                    )
                )
                runner.discard(number)
                stalled += 1
                continue
        phase("baseline" if number == first else "scoring", number)
        result = runner.measure(number, confirmation=False)
        if result.required or result.score.total != plan.search_count:
            raise ValueError("Incomplete search")
        verdict, losses = (
            compare(best, result, plan.max_p95_ms, plan.min_latency_reduction_pct)
            if best
            else ("baseline", 0)
        )
        run.history.append(
            Trial(
                number=number,
                parent=leader,
                settings=settings,
                score=result.score,
                decision=verdict,
                regressions=losses,
                losses=lost_cases(plan, best, result, losses),
                **info,
            )
        )
        if verdict in {"baseline", "improved"}:
            if leader is not None and leader != first:
                runner.discard(leader)
            leader, best, center, stalled = number, result, settings or plan.start, 0
        else:
            runner.discard(number)
            stalled += 1
    else:
        run.stop = "trial_limit"

    if leader != first and 100 * best.score.correct < plan.min_accuracy_pct * best.score.total:
        # Improvements below the floor can guide the search, never win confirmation.
        run.stop = "below_target"
    elif leader != first:
        phase("confirmation", leader)
        original = runner.measure(first, confirmation=True)
        winner = runner.measure(leader, confirmation=True)
        if (
            original.required
            or (winner.required.total if winner.required else None) != plan.required_count
            or (winner.required and winner.required.correct > winner.required.total)
        ):
            raise ValueError("Incomplete required checks")
        if original.score.total != plan.confirmation_count:
            raise ValueError("Incomplete confirmation")
        verdict, losses = compare(original, winner, plan.max_p95_ms, plan.min_latency_reduction_pct)
        if (
            verdict == "improved"
            and 100 * winner.score.correct < plan.min_accuracy_pct * winner.score.total
        ):
            verdict = "below_target"
        if (
            verdict == "improved"
            and winner.required
            and winner.required.correct != winner.required.total
        ):
            verdict = "required_miss"
        run.confirmation = Confirmation(
            required=winner.required,
            challenger=leader,
            baseline=original.score,
            candidate=winner.score,
            regressions=losses,
            losses=lost_cases(plan, original, winner, losses),
            decision=verdict,
        )
        if verdict == "improved":
            run.artifact_sha256 = runner.verify(leader)
            run.recommended_trial = leader
    elif len(run.history) > 1 and all(t.decision == "no_reward_signal" for t in run.history[1:]):
        run.stop = "no_reward_signal"
    run.phase, run.active_trial = "finished", None
    run.state = "recommended" if run.recommended_trial is not None else "kept"
    return run
