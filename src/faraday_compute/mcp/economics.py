"""Explicit serving assumptions, with separate GPU, traffic, and quality denominators."""

from decimal import Decimal
from typing import Annotated

from pydantic import Field, model_validator

from ..inference_budget import USD
from ..learning_models import Contract

Seconds = Annotated[Decimal, Field(ge=0, le=31536000, allow_inf_nan=False, decimal_places=9)]


class Scenario(Contract):
    hourly_usd: USD
    requests: int = Field(strict=True, ge=1, le=10**9)
    correct: int = Field(strict=True, ge=0, le=10**9)
    processing_seconds: Seconds = Field(
        description="Wall time for the complete measured pass, counting each batch once."
    )
    billed_startup_seconds: Seconds
    idle_seconds: Seconds
    other_usd: USD
    reference_usd: USD | None = None
    reference_correct: int | None = Field(None, strict=True, ge=0, le=10**9)

    @model_validator(mode="after")
    def denominators(self):
        if self.processing_seconds <= 0 or self.hourly_usd <= 0:
            raise ValueError("Provide a positive measured duration and rate")
        if self.correct > self.requests or (self.reference_correct or 0) > self.requests:
            raise ValueError("Count each case once")
        if (self.reference_correct is None) != (self.reference_usd is None):
            raise ValueError("Supply both reference cost and coverage or neither")
        return self


def amount(value):
    return format(value, ".12f") if value is not None else None


async def estimate_serving_cost(op, args):
    """Estimate one pass with explicit startup, idle, overhead and accuracy assumptions.
    Reference USD is the total for the same cases. Exclude unbilled capacity waits.
    """
    rate = args.hourly_usd / 3600
    busy = rate * args.processing_seconds
    overhead = rate * args.billed_startup_seconds + args.other_usd
    idle = rate * args.idle_seconds
    total = busy + overhead + idle
    per_correct = total / args.correct if args.correct else None
    baseline = args.reference_usd / args.reference_correct if args.reference_correct else None
    # For this many tasks, vary idle time only, holding setup and other costs fixed.
    remaining = baseline * args.correct - overhead if baseline is not None else None
    parity = None
    if remaining is not None and args.correct and remaining >= busy:
        parity = amount(busy / remaining)
    return {
        "scope": "user_supplied_scenario",
        "model_requests_made": 0,
        "processing_usd": amount(busy),
        "billed_startup_usd": amount(rate * args.billed_startup_seconds),
        "idle_usd": amount(idle),
        "other_usd": amount(args.other_usd),
        "total_usd": amount(total),
        "per_1000_usd": amount(total * 1000 / args.requests),
        "warm_per_1000_usd": amount(busy * 1000 / args.requests),
        "per_correct_usd": amount(per_correct),
        "reference_per_correct_usd": amount(baseline),
        "busy_fraction": amount(
            args.processing_seconds / (args.processing_seconds + args.idle_seconds)
        ),
        "min_busy_fraction_for_cost_per_correct_parity": parity,
        "accuracy": amount(Decimal(args.correct) / args.requests),
        "reference_accuracy": amount(Decimal(args.reference_correct) / args.requests)
        if args.reference_correct is not None
        else None,
    }
