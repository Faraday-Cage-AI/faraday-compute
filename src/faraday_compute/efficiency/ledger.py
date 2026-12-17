"""Workspace-only, synthetic serving replays. Never expose case text or server paths."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from ..learning_models import Digest, Name
from ..models import StrictModel
from .traffic import margin

Count = Annotated[int, Field(strict=True, ge=0, le=10**10)]
Value = Annotated[float, Field(strict=True, ge=0, le=10**8, allow_inf_nan=False)]
Positive = Annotated[float, Field(strict=True, ge=0.000001, le=10**6, allow_inf_nan=False)]
Task = Literal["release", "available", "lookup", "quality", "build", "freight", "support"]


class Score(StrictModel):
    requests: Count
    correct: Count
    unsafe: Count

    @model_validator(mode="after")
    def counts(self):
        if not self.requests or self.correct + self.unsafe > self.requests:
            raise ValueError("Invalid score")
        return self


class Reference(Score):
    model: Name
    digest: Digest
    usd: Positive
    p50_ms: Value
    p95_ms: Value


class Measurement(Score):
    model: Name
    traffic: Name
    digest: Digest
    seconds: Positive
    busy_s: Value
    startup_s: Value
    fit_s: Value
    p50_ms: Value
    p95_ms: Value
    input_tokens: Count
    output_tokens: Count
    correct_input: Count
    correct_output: Count
    model_tokens: Count
    padded_tokens: Count
    tasks: dict[Task, Score]

    @model_validator(mode="after")
    def check(self):
        if (
            self.p50_ms > self.p95_ms
            or self.busy_s > self.seconds
            or self.model_tokens > self.padded_tokens
            or self.model_tokens < self.requests
            or self.input_tokens < self.requests
            or not self.output_tokens
            or self.correct_input > self.input_tokens
            or self.correct_output > self.output_tokens
            or bool(self.correct_input) != bool(self.correct)
            or bool(self.correct_output) != bool(self.correct)
            or any(
                sum(getattr(x, k) for x in self.tasks.values()) != getattr(self, k)
                for k in ("requests", "correct", "unsafe")
            )
        ):
            raise ValueError("Inconsistent serving measurement")
        return self


class FunctionRun(Score):
    """One private Lambda serving a compiled head. No prompt text or AWS identifiers."""

    model: Name
    traffic: Name
    digest: Digest
    receipt: Digest
    archive: Digest
    group: Digest
    region: Literal["us-east-1"]
    platform: Literal["lambda-arm64-128mb"]
    method: Literal["direct", "ensemble", "expanded"]
    direct_correct: Count
    seconds: Positive
    compile_s: Positive
    # Billable invocations include attempts that fail or are retried.
    calls: Count
    cold: Count
    throttles: Count
    failures: Count
    billed_ms: Count
    response_bytes: Count
    init_ms: Value
    handler_p95_ms: Value
    p50_ms: Value
    p95_ms: Value
    input_tokens: Count
    output_tokens: Count
    correct_input: Count
    correct_output: Count
    tasks: dict[Task, Score]

    @model_validator(mode="after")
    def check(self):
        if (
            self.p50_ms > self.p95_ms
            or self.p95_ms > self.seconds * 1000 + 0.001
            or self.direct_correct > self.requests
            or self.correct + self.unsafe + self.failures > self.requests
            or self.cold > self.calls
            or self.calls * 32 < self.requests - self.failures
            or self.billed_ms < self.calls
            or self.init_ms > self.billed_ms
            or self.handler_p95_ms > self.billed_ms
            or bool(self.init_ms) != bool(self.cold)
            or self.response_bytes < self.calls
            or self.input_tokens < self.requests
            or self.correct_input > self.input_tokens
            or self.correct_output > self.output_tokens
            or bool(self.correct_input) != bool(self.correct)
            or bool(self.correct_output) != bool(self.correct)
            or any(
                sum(getattr(x, k) for x in self.tasks.values()) != getattr(self, k)
                for k in ("requests", "correct", "unsafe")
            )
        ):
            raise ValueError("Inconsistent Lambda measurement")
        return self


class Candidate(StrictModel):
    """Explicitly pinned for local trials. No AWS receipt is implied."""

    model: Name
    archive: Digest
    method: Literal["direct", "ensemble", "expanded"]


class Evidence(StrictModel):
    tenant: Name
    evidence_kind: Literal["synthetic-structured-v1"]
    gpu: Name
    gpu_hour: Positive
    receipts: Digest
    candidates: list[Candidate] = Field(default_factory=list, max_length=16)
    functions: list[FunctionRun] = Field(default_factory=list, max_length=96)
    rows: list[Measurement] = Field(min_length=1, max_length=128)
    overloaded: dict[Name, list[Name]] = Field(default_factory=dict, max_length=32)
    references: list[Reference] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def matched(self):
        jobs = {}
        seen = set()
        for x in self.rows:
            key = (x.model, x.traffic)
            signature = (
                x.digest,
                x.requests,
                x.input_tokens,
                {k: v.requests for k, v in x.tasks.items()},
            )
            if key in seen or jobs.setdefault(x.traffic, signature) != signature:
                raise ValueError("Unmatched or duplicate rows")
            seen.add(key)
        receipts = set()
        groups = {}
        for x in self.functions:
            signature = (
                x.digest,
                x.requests,
                x.input_tokens,
                {k: v.requests for k, v in x.tasks.items()},
            )
            if jobs.setdefault(x.traffic, signature) != signature or x.receipt in receipts:
                raise ValueError("Unmatched Lambda traffic or duplicate receipt")
            if not any(row.model == x.model for row in self.rows):
                raise ValueError("Missing source checkpoint")
            receipts.add(x.receipt)
            peers = groups.setdefault(x.group, [])
            if any(
                peer.model == x.model or peer.traffic != x.traffic or peer.method != x.method
                for peer in peers
            ):
                raise ValueError("Invalid concurrent group")
            peers.append(x)
        archives = {item.archive for item in self.functions}
        for item in self.candidates:
            if item.archive in archives or not any(row.model == item.model for row in self.rows):
                raise ValueError("Local candidates must be distinct and have a source model")
            archives.add(item.archive)
        for traffic, models in self.overloaded.items():
            if (
                not models
                or len(set(models)) != len(models)
                or any((m, traffic) in seen for m in models)
            ):
                raise ValueError("Inconsistent overload receipt")
        if any(
            r.p50_ms > r.p95_ms
            or not any(r.digest == x.digest and r.requests == x.requests for x in self.rows)
            for r in self.references
        ):
            raise ValueError("Unmatched frontier receipt")
        return self


class Prices(StrictModel):
    reference_input: Positive = 0.10
    reference_output: Positive = 0.50
    other_hour: Value = 0.25
    session_s: Positive = 3600.0
    correct_only: StrictBool = True
    gpu_hour: Positive | None = None
    build_usd: Value = 0
    traffic: Name | None = None
    min_task_accuracy: float = Field(0.99, strict=True, ge=0, le=1, allow_inf_nan=False)
    max_p95_ms: Positive = 250


def compare(x: Measurement, settings: Prices, hourly: float):
    rates = margin(
        dict(
            seconds=x.seconds,
            prompt=x.correct_input if settings.correct_only else x.input_tokens,
            output=x.correct_output if settings.correct_only else x.output_tokens,
        ),
        gpu_hour=hourly,
        other_hour=settings.other_hour,
        reference_input=settings.reference_input,
        reference_output=settings.reference_output,
        startup_s=x.startup_s,
        session_s=settings.session_s,
    )
    cost = rates["cost_usd"]
    per_second = (hourly + settings.other_hour) / 3600
    active = per_second * x.busy_s
    warm = per_second * x.seconds
    allowance = rates["revenue_usd"] * 0.30
    weakest = min(score.correct / score.requests for score in x.tasks.values())
    misses = []
    if not rates["meets_cost_target"]:
        misses.append("margin")
    if not x.correct or weakest < settings.min_task_accuracy:
        misses.append("task_accuracy")
    if x.unsafe:
        misses.append("false_positive")
    if x.p95_ms > settings.max_p95_ms:
        misses.append("latency")
    return {
        "limits_missed": misses,
        "worst_task_accuracy": weakest,
        "busy_usd": active,
        "idle_usd": warm - active,
        "startup_usd": max(0.0, cost - warm),
        "cost_limit_usd": allowance,
        # A lower bound, holding busy time fixed and removing all waiting and startup.
        "busy_cost_ratio": active / allowance if allowance else None,
        "max_all_in_hourly": allowance
        * 3600
        / (x.seconds * (1 + x.startup_s / settings.session_s)),
        **x.model_dump(),
        **rates,
        "rps": x.requests / x.seconds,
        "accuracy": x.correct / x.requests,
        "warm_usd": warm,
        "usd_per_1000_correct": 1000 * cost / x.correct if x.correct else None,
        "required_rps": x.requests / x.seconds * rates["required_throughput_ratio"]
        if rates["required_throughput_ratio"]
        else None,
        "cost_per_million_model_inputs": cost * 1_000_000 / x.model_tokens,
    }


def installed(
    path: Path | None, tenant: str, *, validate=Evidence.model_validate_json
) -> Evidence | None:
    if not path:
        return None
    with path.open("rb") as file:
        raw = file.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024:
        raise ValueError("Oversize report")
    evidence = validate(raw)
    if tenant != evidence.tenant:
        return None
    return evidence


def function_cost(x: FunctionRun, prices: Prices, peers: list[FunctionRun]):
    # Lambda US East (N. Virginia), first paid Arm tier. One GB is 1e9
    # bytes here for a conservative transfer allowance. No credits applied.
    elapsed = max(peer.seconds for peer in peers)
    attempts = x.calls + x.throttles
    request = attempts * 0.20 / 1e6
    duration = x.billed_ms * 0.125 * 0.0000133334 / 1000
    transfer = x.response_bytes * 0.09 / 1e9
    variable = request + duration + transfer
    overhead = elapsed * prices.other_hour / 3600
    assigned = overhead / len(peers)
    build = prices.build_usd * elapsed / prices.session_s
    cost = variable + assigned + build
    inp = x.correct_input if prices.correct_only else x.input_tokens
    out = x.correct_output if prices.correct_only else x.output_tokens
    ref = (inp * prices.reference_input + out * prices.reference_output) / 1e6
    sale = ref / 2
    limit = 0.30 * sale
    # At k times this request rate, k * (limit - variable) must cover
    # fixed cost. This projection assumes unchanged mix and batch density.
    fixed = assigned + build
    needed = None
    if limit > variable:
        needed = fixed / (limit - variable)
    elif sale and limit == variable and not fixed:
        needed = 0.0
    # How much could a metered service charge *instead of* hourly overhead?
    # This checkpoint only pays for its own attempts, even in shared windows.
    allowance = limit - variable - build
    return {
        **x.model_dump(),
        "accuracy": x.correct / x.requests,
        "group_seconds": elapsed,
        "build_usd": build,
        "rps": x.requests / x.seconds,
        "aws_usd_per_1000_correct": variable * 1000 / x.correct if x.correct else None,
        "checkpoints": len(peers),
        "requests_usd": request,
        "duration_usd": duration,
        "transfer_usd": transfer,
        "variable_usd": variable,
        "overhead_usd": assigned,
        "cost_usd": cost,
        "cost_per_million": cost * 1e6 / (inp + out) if inp + out else None,
        "usd_per_1000_correct": 1000 * cost / x.correct if x.correct else None,
        "reference_usd": ref,
        "revenue_usd": sale,
        "margin": 1 - cost / sale if sale else None,
        "standalone_margin": 1 - (variable + overhead + build) / sale if sale else None,
        "cost_to_budget_ratio": cost / limit if limit else None,
        "required_throughput_ratio": needed,
        "cost_limit_usd": limit,
        "max_other_hour": allowance * 3600 / elapsed * len(peers),
        "max_overhead_per_million_calls": allowance * 1e6 / attempts
        if sale and attempts and allowance >= 0
        else None,
        "required_rps": needed * x.requests / x.seconds if needed is not None else None,
        "meets_cost_target": bool(sale and cost <= limit),
    }


def estimate(evidence: Evidence | None, prices: Prices):
    if evidence is None:
        return {"available": False}
    choices = list(dict.fromkeys(x.traffic for x in evidence.rows))
    traffic = prices.traffic or choices[0]
    if traffic not in choices:
        raise ValueError("Unknown traffic")
    rows = [x for x in evidence.rows if x.traffic == traffic]
    hourly = prices.gpu_hour or evidence.gpu_hour
    extra = {}
    if evidence.functions:
        concurrent = {}
        for x in evidence.functions:
            concurrent.setdefault(x.group, []).append(x)
        extra["functions"] = [
            function_cost(x, prices, concurrent[x.group]) for x in evidence.functions
        ]
        extra["function_basis"] = (
            "US East Arm Lambda at 128 MB. One overhead allocation across simultaneous "
            "checkpoints. Includes billed starts, retries and estimated transfer. "
            "Client latency includes the queue and network. Build cost defaults to zero."
        )
    results = [compare(x, prices, hourly) for x in rows]
    eligible = [r for r in results if not r["limits_missed"]]
    best = min(
        eligible, key=lambda r: (r["usd_per_1000_correct"], r["p95_ms"], r["model"]), default=None
    )
    return {
        **extra,
        "lowest_qualifying_model": best["model"] if best else None,
        "available": True,
        "kind": evidence.evidence_kind,
        "receipts": evidence.receipts,
        "traffic": traffic,
        "choices": choices,
        "gpu": evidence.gpu,
        "measured_hourly": evidence.gpu_hour,
        "hourly": hourly,
        "prices": prices.model_dump(),
        "discount": 0.50,
        "target": 0.70,
        "basis": "o200k_base visible text. Local worker queue through formatting. "
        "Startup amortized. Training excluded. List-price comparison.",
        "rows": results,
        "overloaded": evidence.overloaded,
        "references": [r.model_dump() for r in evidence.references if r.digest == rows[0].digest],
    }
