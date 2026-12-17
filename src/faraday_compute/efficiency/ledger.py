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


class Evidence(StrictModel):
    tenant: Name
    evidence_kind: Literal["synthetic-structured-v1"]
    gpu: Name
    gpu_hour: Positive
    receipts: Digest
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
    traffic: Name | None = None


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
    return {
        **x.model_dump(),
        **rates,
        "rps": x.requests / x.seconds,
        "accuracy": x.correct / x.requests,
        "warm_usd": (hourly + settings.other_hour) * x.seconds / 3600,
        "usd_per_1000_correct": 1000 * cost / x.correct if x.correct else None,
        "required_rps": x.requests / x.seconds * rates["required_throughput_ratio"]
        if rates["required_throughput_ratio"]
        else None,
        "cost_per_million_model_inputs": cost * 1_000_000 / x.model_tokens,
    }


def installed(path: Path | None, tenant: str) -> Evidence | None:
    if not path:
        return None
    with path.open("rb") as file:
        raw = file.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024:
        raise ValueError("Oversize report")
    evidence = Evidence.model_validate_json(raw)
    if tenant != evidence.tenant:
        return None
    return evidence


def estimate(evidence: Evidence | None, prices: Prices):
    if evidence is None:
        return {"available": False}
    choices = list(dict.fromkeys(x.traffic for x in evidence.rows))
    traffic = prices.traffic or choices[0]
    if traffic not in choices:
        raise ValueError("Unknown traffic")
    rows = [x for x in evidence.rows if x.traffic == traffic]
    hourly = prices.gpu_hour or evidence.gpu_hour
    return {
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
        "rows": [compare(x, prices, hourly) for x in rows],
        "overloaded": evidence.overloaded,
        "references": [r.model_dump() for r in evidence.references if r.digest == rows[0].digest],
    }
