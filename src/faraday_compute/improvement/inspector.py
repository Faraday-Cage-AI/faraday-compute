"""Recheck the approved source on every drill-down. No model calls or artifact writes."""

import json
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator

from ..environment_demo import example
from ..learning_models import Digest
from ..models import StrictModel
from ..store import Conflict
from .contracts import CaseReference, LostCase, Request, Score

UNAVAILABLE = "Reopen the run. This development case is no longer available."


class Selection(CaseReference):
    run_id: Digest
    trial: int = Field(strict=True, ge=1, le=12)


class ToolStep(StrictModel):
    step: int = Field(strict=True, ge=1, le=8)
    tool: int = Field(strict=True, ge=1, le=8)
    arguments: int = Field(strict=True, ge=0)
    result: Literal["object", "array", "string", "number", "boolean", "null"]
    # Only built-in public fixtures have a renderable payload. Arbitrary
    # tool names, keys, values and model-generated text never cross the API.
    fixture: Literal["stock-low", "stock-full", "order", "code"] | None = None
    public_fields: str | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        max_length=100,
        pattern=(
            r"^id = sample-0[0-5][0-9] → (status = (available|waiting-for-parts)"
            r"|def example\(\): return [0-9]{1,3})$"
        ),
    )


class Inspection(Selection):
    reference_trial: int = Field(strict=True, ge=0, le=11)
    reference: Score
    candidate: Score
    failure: LostCase
    steps: list[ToolStep] = Field(max_length=8)
    model_requests_made: Literal[0] = 0

    @model_validator(mode="after")
    def paired(self):
        if (
            self.reference_trial >= self.trial
            or self.reference.total != self.candidate.total
            or self.reference.correct > self.reference.total
            or self.candidate.correct >= self.candidate.total
            or not self.reference.correct
            or self.failure.position != self.position
            or self.position > self.reference.total
            or [s.step for s in self.steps] != list(range(1, len(self.steps) + 1))
            or any(s.tool > s.step for s in self.steps)
            or (self.failure.selected_call or 0) > len(self.steps)
            or (self.failure.step or 0) > len(self.steps) + 1
        ):
            raise ValueError("Inconsistent development case")
        return self


@lru_cache(maxsize=1)
def public_fixtures():
    _, body = example("demo")
    return [json.loads(line)["calls"][0] for line in body.splitlines()]


def describe_step(calls, step):
    item = calls[step - 1]
    name = item["name"]
    # Number identical tools consistently within one example, even for repeated calls.
    first = next(i for i, c in enumerate(calls, 1) if c["name"] == name)
    value = item["result"]
    kind = {dict: "object", list: "array", str: "string", bool: "boolean", type(None): "null"}
    detail = ToolStep(
        step=step,
        tool=first,
        arguments=len(item["arguments"]),
        result=kind.get(type(value), "number"),
    )
    if name == "stock" and item["arguments"] == {} and value in ("low", "full"):
        detail.fixture = "stock-low" if value == "low" else "stock-full"
    elif name in {"erp.get_order", "code.read_function"}:
        for public in public_fixtures():
            if all(item[k] == public[k] for k in ("name", "arguments", "result")):
                detail.fixture = "code" if name == "code.read_function" else "order"
                result = public["result"]
                display = (
                    " ".join(result["source"].split())
                    if "source" in result
                    else "status = " + result["status"]
                )
                detail.public_fields = "id = " + public["arguments"]["id"] + " → " + display
                break
    return detail


def inspect_case(service, run, selection: Selection, synthetic_only):
    plan = run.plan
    if (
        plan.run_id != selection.run_id
        or plan.evidence_kind != "synthetic"
        or run.state not in {"kept", "recommended"}
        or run.phase != "finished"
    ):
        raise Conflict(UNAVAILABLE)
    try:
        by_number = {row.number: row for row in run.history}
        if len(by_number) != len(run.history):
            raise ValueError()
        trial = by_number[selection.trial]
        if selection.stage == "confirmation":
            comparison = run.confirmation
            if not comparison or comparison.challenger != selection.trial:
                raise ValueError()
            parent = run.history[0].number
            left, right = comparison.baseline, comparison.candidate
        else:
            comparison = trial
            parent = trial.parent
            left, right = by_number[parent].score, trial.score
        lost = next(c for c in comparison.losses or [] if c.position == selection.position)
        if (
            parent >= selection.trial
            or not left
            or not right
            or left.total != right.total
            or not left.correct
            or left.correct < comparison.regressions
        ):
            raise ValueError()
        request = Request.model_validate(plan.model_dump(include=set(Request.model_fields)))
        inputs = service.inputs(request, synthetic_only)
        if inputs.plan != plan:
            raise ValueError()
        row = getattr(inputs, selection.stage)[selection.position - 1]
        if row["id"] != selection.case_id:
            raise ValueError()
        calls = row["calls"] if plan.metric == "replay" else []
        if lost.step and lost.step > len(calls) + 1:
            raise ValueError()
        if lost.selected_call is not None and (
            lost.selected_call > len(calls)
            or lost.step > len(calls)
            or (
                lost.selected_call
                and calls[lost.selected_call - 1]["name"] == calls[lost.step - 1]["name"]
            )
        ):
            raise ValueError()
        return Inspection(
            **selection.model_dump(),
            reference_trial=parent,
            reference=left,
            candidate=right,
            failure=lost,
            steps=[describe_step(calls, i) for i in range(1, len(calls) + 1)],
        )
    except (StopIteration, KeyError, IndexError, OSError, ValueError, TypeError):
        raise Conflict(UNAVAILABLE) from None
