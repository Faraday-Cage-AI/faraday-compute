"""Price independent or matched checkpoint checks on one full dataset (Roma FC-53)."""

import math
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt, model_validator

from .checkpoint_comparison import (
    MAX_CANDIDATES,
    MatchedReview,
    RunID,
    _observe,
    comparison_target,
    matched_review,
)
from .learning_models import Contract, Digest
from .managed_compute_budget import MIN_STAGE_SECONDS
from .managed_models import ManagedEvaluation
from .managed_serving import active_session
from .matched_evaluation import held_out_digest
from .matched_evaluation import plan as match_test
from .store import Conflict

Amount = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,13})\.[0-9]{6}$")]


class Limit(Contract):
    seconds: StrictInt = Field(ge=MIN_STAGE_SECONDS, le=900)
    hold_usd: Amount


class Check(Contract):
    run_id: RunID
    evaluation_run_id: RunID
    model_sha256: Digest
    state: Literal["graded", "needs_check"]
    standard: Limit | None
    shorter: Limit | None

    @model_validator(mode="after")
    def valid_limits(self):
        if self.state == "graded":
            if self.standard or self.shorter:
                raise ValueError("A recorded grade needs no new hold")
        elif (
            not self.standard
            or Decimal(self.standard.hold_usd) <= 0
            or self.shorter
            and (
                self.shorter.seconds >= self.standard.seconds
                or not 0 < Decimal(self.shorter.hold_usd) < Decimal(self.standard.hold_usd)
            )
        ):
            raise ValueError("Invalid evaluation limits")
        return self


class Total(Contract):
    hold_usd: Amount
    shortfall_usd: Amount


def _amount(checks, shorter):
    limits = [(item.shorter if shorter else None) or item.standard for item in checks]
    return sum((Decimal(limit.hold_usd) for limit in limits if limit), Decimal(0))


class CheckpointPlan(Contract):
    profile_sha256: Digest
    dataset_id: Digest
    test_sha256: Digest
    grader_sha256: Digest
    settings_sha256: Digest | None = Field(default=None, exclude_if=lambda v: v is None)
    settings: ManagedEvaluation
    held_out_cases: StrictInt = Field(ge=1)
    checks: list[Check] = Field(min_length=2, max_length=MAX_CANDIDATES + 1)
    standard: Total
    shorter: Total | None
    reserved: StrictBool
    serving_requests: StrictInt

    @model_validator(mode="after")
    def verified_totals(self):
        if (
            self.reserved
            or self.serving_requests != 0
            or self.settings.max_samples < self.held_out_cases
            or len({c.run_id for c in self.checks}) != len(self.checks)
            or len({c.evaluation_run_id for c in self.checks}) != len(self.checks)
            or len({c.model_sha256 for c in self.checks}) != len(self.checks)
            or bool(self.shorter) != any(c.shorter for c in self.checks)
            or Decimal(self.standard.hold_usd) != _amount(self.checks, False)
            or self.shorter
            and Decimal(self.shorter.hold_usd) != _amount(self.checks, True)
        ):
            raise ValueError("Inconsistent checkpoint plan")
        return self


def _buffered_seconds(quote):
    # Offer the same two-minute buffer as Studio only after a measured startup.
    floor = quote.get("evaluation_floor_seconds")
    startup = quote.get("original_startup_ms")
    if quote.get("source_profile_sha256") and floor and startup and 0 < startup <= floor * 1000:
        return (math.ceil(floor / 60) + 2) * 60
    return None


def _limits(saved, db, side, seconds):
    def review(duration):
        q = saved.review_evaluation(db, side.run_id, "checkpoint", duration, include_blocked=True)
        if (
            q["checkpoint_sha256"] != side.model_sha256
            or q["test_sha256"] != side.test_sha256
            or q.get("previous_grade", side.run_id) != side.evaluation_run_id
        ):
            raise Conflict("The evaluations changed. Refresh this comparison.")
        return Limit(seconds=duration, hold_usd=format(Decimal(q["max_serving_usd"]), ".6f")), q

    standard, quote = review(seconds)
    duration = _buffered_seconds(quote)
    if duration is not None and duration < seconds:
        shorter, _ = review(duration)
        if Decimal(shorter.hold_usd) < Decimal(standard.hold_usd):
            return standard, shorter
    return standard, None


def _total(runs, db, amount):
    shortfall = Decimal(0)
    if amount:
        blocked = runs.review_capacity(
            runs.funding_blocks(db, amount, runs.require_inference_budget(db), 0),
            runs.journal.capacity(db, runs.profile),
            amount,
            True,
        )
        # One dollar covers a dollar of both the project and workspace limit.
        # Concurrency is checked per start and does not affect the price.
        for issue in blocked.get("launch_blockers", []):
            if issue["reason"] != "active_runs":
                shortfall = max(shortfall, Decimal(issue["shortfall_usd"]))
    return Total(hold_usd=format(amount, ".6f"), shortfall_usd=format(shortfall, ".6f"))


class PairLimit(Limit):
    remaining_hold_usd: Amount
    shortfall_usd: Amount


class MatchedCheckPlan(MatchedReview):
    profile_sha256: Digest
    remaining_checks: StrictInt = Field(ge=0, le=2)
    standard: PairLimit | None
    shorter: PairLimit | None
    reserved: StrictBool
    serving_requests: StrictInt = Field(ge=0, le=0)

    @model_validator(mode="after")
    def check_prices(self):
        sides = self.baseline, self.candidate
        if (
            self.reserved
            or any(side.state == "active" for side in sides)
            or self.remaining_checks != sum(side.state != "graded" for side in sides)
            or bool(self.standard) != bool(self.remaining_checks)
            or self.shorter
            and (
                not self.standard
                or self.shorter.seconds >= self.standard.seconds
                or Decimal(self.shorter.hold_usd) >= Decimal(self.standard.hold_usd)
            )
        ):
            raise ValueError("Inconsistent matched evaluation plan")
        for limit in (self.standard, self.shorter):
            if limit and (
                Decimal(limit.hold_usd) <= 0
                or Decimal(limit.remaining_hold_usd)
                != self.remaining_checks * Decimal(limit.hold_usd)
            ):
                raise ValueError("Inconsistent matched evaluation price")
        return self


def _plan_pair(saved, db, ids, pin, seconds):
    """Quote both missing sides on one snapshot. Never issue a start token."""
    runs = saved.runs
    a, b = (runs.journal.get(key, db) for key in ids)
    spec = match_test(runs, db, a, b)
    if any(parent["source"]["evidence_kind"] != "synthetic" for parent in (a, b)):
        raise Conflict("Choose two synthetic checkpoints to estimate a matched test.")
    review = matched_review(runs, db, a, b, spec)
    sides = review.baseline, review.candidate
    if any(side.state == "active" for side in sides):
        raise Conflict("Wait for the private evaluation to finish before pricing the pair.")
    missing = [
        (side, peer)
        for side, peer in zip(sides, reversed(ids), strict=True)
        if side.state != "graded"
    ]

    def price(duration):
        amounts = set()
        measured = []
        for side, peer in missing:
            quote = saved.review_evaluation(
                db, side.run_id, "checkpoint", duration, include_blocked=True, match_with=peer
            )
            if (
                quote["matched_test"] != spec.model_dump(mode="json")
                or quote.get("max_input_tokens") != review.max_input_tokens
                or quote["remaining_checks"] != len(missing)
                or quote["previous_attempt"] != side.evaluation_run_id
            ):
                raise Conflict("The evaluations changed. Refresh this comparison.")
            amounts.add(Decimal(quote["max_serving_usd"]))
            measured.append(_buffered_seconds(quote))
        if len(amounts) != 1:
            raise Conflict("Review the two evaluation costs separately.")
        amount = amounts.pop()
        total = _total(runs, db, amount * len(missing))
        limit = PairLimit(
            seconds=duration,
            hold_usd=format(amount, ".6f"),
            remaining_hold_usd=total.hold_usd,
            shortfall_usd=total.shortfall_usd,
        )
        return limit, measured

    standard = shorter = None
    if missing:
        standard, measured = price(seconds)
        # One shared deadline must allow time for the slower of the two checks.
        if all(measured) and max(measured) < seconds:
            alternative, _ = price(max(measured))
            if Decimal(alternative.hold_usd) < Decimal(standard.hold_usd):
                shorter = alternative
    result = MatchedCheckPlan(
        **review.model_dump(mode="json"),
        profile_sha256=pin,
        remaining_checks=len(missing),
        standard=standard,
        shorter=shorter,
        serving_requests=0,
        reserved=False,
    )
    runs.check_profile(pin)
    return result.model_dump(mode="json")


def plan_checks(saved, ids, *, matched=False):
    runs = saved.runs
    profile = runs.profile
    if not (profile and profile.compute.aws and profile.serve_saved) or profile.customer_cloud:
        raise Conflict("Choose a managed AWS pool to estimate saved checkpoint checks.")
    if not 2 <= len(ids) <= MAX_CANDIDATES + 1 or len(set(ids)) != len(ids):
        raise Conflict("Choose 2 to 10 different saved checkpoints.")
    if matched and len(ids) != 2:
        raise Conflict("Choose exactly two checkpoints for a matched test.")
    pin = runs.profile_sha256()
    seconds = min(900, profile.compute.aws.max_serving_seconds)
    checks = []
    parents = []
    observations = []
    common = None
    with runs.store.connection() as db:
        db.execute("BEGIN")
        if matched:
            return _plan_pair(saved, db, ids, pin, seconds)
        for key in ids:
            side = _observe(runs, db, key, True, False)
            parent = runs.journal.get(key, db)
            source = parent["source"]
            count = source.get("counts", {}).get("test")
            test = held_out_digest(parent)
            identity = (source["id"], test, count, side.settings)
            if (
                parent["phase"] != "stopped"
                or source["evidence_kind"] != "synthetic"
                or side.customer_compute
                or side.raw_order_minimum is not None
                or type(count) is not int
                or count < 1
                or parent["result"]["evaluation"].get("total") != count
                or not side.settings
                or side.settings.max_samples < count
                or not side.scores
                or side.scores.total != count
                or side.test_sha256 != test
                or common
                and common != identity
                or any(c.model_sha256 == side.model_sha256 for c in observations)
            ):
                raise Conflict(
                    "Choose distinct synthetic checkpoints with the same full test and settings."
                )
            common = identity
            if active_session(db, parent):
                raise Conflict("Wait for the active session to finish and refresh this comparison.")
            parents.append(parent)
            observations.append(side)
        grader, execution = comparison_target(runs, parents, common[3], observations)
        for side in observations:
            # Include failed gates. Never price another attempt just because a score was low.
            graded = (
                side.receipt_verified
                and side.grader_sha256 == grader
                and side.settings_sha256 == execution
            )
            standard, shorter = (None, None) if graded else _limits(saved, db, side, seconds)
            checks.append(
                Check(
                    run_id=side.run_id,
                    evaluation_run_id=side.evaluation_run_id,
                    model_sha256=side.model_sha256,
                    state="graded" if graded else "needs_check",
                    standard=standard,
                    shorter=shorter,
                )
            )
        plan = CheckpointPlan(
            profile_sha256=pin,
            dataset_id=common[0],
            test_sha256=common[1],
            held_out_cases=common[2],
            settings=common[3],
            grader_sha256=grader,
            settings_sha256=execution,
            checks=checks,
            standard=_total(runs, db, _amount(checks, False)),
            shorter=_total(runs, db, _amount(checks, True))
            if any(c.shorter for c in checks)
            else None,
            serving_requests=0,
            reserved=False,
        )
        runs.check_profile(pin)
        return plan.model_dump(mode="json")
