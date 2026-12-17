"""Explicit serving assumptions, with separate GPU, traffic, and quality denominators."""

from decimal import Decimal
from typing import Annotated
from urllib.parse import urlencode

from pydantic import Field, model_validator

from ..efficiency import student_capacity, try_head
from ..efficiency.ledger import Evidence, Prices, estimate
from ..inference_budget import USD
from ..learning_models import Contract
from .operator import Problem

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


async def compare_serving_replay(op, args: Prices):
    """Read a synthetic traffic replay. Omit traffic first to discover measured choices.
    Inputs are USD/hour and USD/million visible text tokens. The default charges only correct
    replies at half list price. When installed, functions lists all private Lambda tests
    independently of GPU traffic selection. build_usd is per checkpoint and amortized
    over session_s. For each function, cost_limit_usd is the spend allowed at 70% margin.
    required_rps holds the workload mix and batching constant. max_overhead_per_million_calls
    replaces hourly overhead with a fee per million attempts, including throttles.
    The lowest qualifying GPU row meets the margin, per-task accuracy,
    zero false positives and p95 limits. Busy cost excludes startup and waiting.
    Training is separate. No GPU or provider calls are made.
    """
    if op.workspace != "home":
        raise Problem("Open the home operator to review its synthetic replay.")
    payload = await op.request("operator/inference-study/replay")
    if payload is None:
        return {"available": False}
    observed = Evidence.model_validate(payload)
    if observed.tenant != op.tenant:
        raise Problem("This report belongs to another operator.")
    return estimate(observed, args)


async def list_compiled_models(op, args):
    """List installed finite classifiers in the home operator by package SHA-256."""
    if op.workspace != "home":
        raise Problem("Use the home operator for its compiled checkpoints.")
    items = await op.request("operator/inference-study/heads")
    return {"models": [try_head.Head.model_validate(x).model_dump() for x in items]}


async def predict_compiled_model(op, args: try_head.Trial):
    """Try one synthetic example with an installed structured classifier.
    Supply archive from list_compiled_models. CPU only. No paid calls, storage or business actions.
    """
    if op.workspace != "home":
        raise Problem("Use the home operator for its compiled checkpoints.")
    result = try_head.Prediction.model_validate(
        await op.request("operator/inference-study/predict", args.model_dump(mode="json"))
    )
    if result.archive != args.archive:
        raise Problem("The operator returned an unexpected checkpoint.")
    return result.model_dump(mode="json")


async def predict_compiled_batch(op, args: try_head.BatchTrial):
    """Run 1 to 32 ordered synthetic examples on one installed classifier.
    Use an archive from list_compiled_models. CPU only, no paid calls or business actions.
    """
    if op.workspace != "home":
        raise Problem("Use the home operator for its compiled checkpoints.")
    result = try_head.BatchPrediction.model_validate(
        await op.request("operator/inference-study/predict-batch", args.model_dump(mode="json"))
    )
    if result.archive != args.archive or len(result.predictions) != len(args.examples):
        raise Problem("The operator returned an unexpected checkpoint or prediction count.")
    return result.model_dump(mode="json")


async def compare_serving_capacity(op, args: student_capacity.Query):
    """Estimate AWS Arm costs for local structured replays. No cloud resources are created.
    Set classifiers=true for measured student traffic by teacher and task.
    Check failures and unsafe counts separately. Where measured, pressure includes
    the training CPU target, queue limits, peak pending rows and pre-dispatch rejections.
    Rates in USD per million compact tokens. Revenue counts correct replies at half list.
    Duty is the share of a paid hour carrying the tested burst pattern. Reserve is added
    to compute, load balancer, IPv4, transfer and a $0.01/hour operating allowance.
    """
    if op.workspace != "home":
        raise Problem("Open the home operator for its capacity report.")
    return await op.request("operator/inference-study/capacity?" + urlencode(args.model_dump()))
