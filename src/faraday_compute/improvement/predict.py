"""Short-lived previews of new inputs against a verified, locally tested checkpoint."""

import os
import subprocess
import sys
import time
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, model_validator

from ..environment_models import RecordedCall
from ..learning_models import Contract, Digest
from ..local_lora.orders import format_order, identity
from ..models import StrictModel
from ..reviewed_uploads import CONTACT, CONTROL, MARKER, redact
from ..source_data import encode, sha
from ..store import Conflict
from .final import FinalTests, TestPlan, prepare
from .inputs import _rows

MAX_SECONDS = 60
REVIEW_SECONDS = 300


def safe_text(value):
    return bool(value.strip()) and not (
        "<|" in value
        or CONTACT.search(value)
        or CONTROL.search(value)
        or MARKER in value
        or redact(value)[1]
    )


class CheckpointInput(Contract):
    prompt: str = Field(min_length=1, max_length=4000)
    calls: list[RecordedCall] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def check(self):
        calls = [c.model_dump(mode="json") for c in self.calls]
        if not safe_text(self.prompt) or redact(calls)[1] or not safe_text(encode(calls).decode()):
            raise ValueError("Remove sensitive data and special tokens")
        for call in self.calls:
            if len(encode(call.result)) > 16000 or any(
                not k or len(k) > 100 for k in call.arguments
            ):
                raise ValueError("Check recorded arguments and results")
        return self


class PredictionRequest(Contract):
    evidence_kind: Literal["synthetic", "customer"]
    examples: list[CheckpointInput] = Field(min_length=1, max_length=8)

    def fingerprint(self):
        return sha(encode([item.model_dump(mode="json") for item in self.examples]))


class PredictionPlan(StrictModel):
    review_id: UUID
    checkpoint: TestPlan
    inputs_sha256: Digest
    calls_per_input: list[int] = Field(min_length=1, max_length=8)
    order_balance: Literal["v1"] | None
    max_length: int = Field(gt=0, strict=True)
    max_completion_length: int = Field(gt=0, strict=True)
    timeout_seconds: int = Field(gt=0, le=MAX_SECONDS, strict=True)

    def digest(self):
        return sha(encode(["checkpoint-prediction-v1", self.model_dump(mode="json")]))

    def matches(self, body):
        return (
            self.inputs_sha256 == body.fingerprint()
            and self.checkpoint.evidence_kind == body.evidence_kind
            and self.calls_per_input == [len(ex.calls) for ex in body.examples]
        )


class CheckpointApproval(PredictionRequest):
    review_id: UUID
    approved_prediction_id: Digest
    approved: StrictBool


class Answer(StrictModel):
    status: Literal["answered", "incomplete", "unrecorded_action", "invalid_output"]
    output: str | None = Field(max_length=16000)
    input_tokens: int = Field(strict=True, gt=0)
    output_tokens: int = Field(strict=True, ge=0)
    replayed_calls: int = Field(strict=True, ge=0, le=8)
    ms: float = Field(ge=0, le=MAX_SECONDS * 1000, allow_inf_nan=False)

    @model_validator(mode="after")
    def safe_output(self):
        if (self.output is not None) != (self.status == "answered") or (
            self.output is not None and not safe_text(self.output)
        ):
            raise ValueError("No usable answer")
        return self


class Predictions(StrictModel):
    prediction_id: Digest
    predictions: list[Answer] = Field(min_length=1, max_length=8)
    seconds: float = Field(ge=0, allow_inf_nan=False)
    retained: Literal[False]
    provider_requests: Literal[0]

    def check(self, plan):
        if plan.digest() != self.prediction_id:
            raise ValueError("Unexpected prediction")
        for n, item in zip(plan.calls_per_input, self.predictions, strict=True):
            if item.replayed_calls > n or (item.status == "answered" and item.replayed_calls != n):
                raise ValueError("Incorrect recorded call count")
            actions = item.replayed_calls + 1
            if (
                item.input_tokens > actions * plan.max_length
                or item.output_tokens > actions * plan.max_completion_length
            ):
                raise ValueError("Unexpected token usage")
        return self


def fresh_inputs(inputs, manifest, filename, body):
    """Reject duplicates across partitions without revealing which partition matched."""
    workflow = inputs.plan.metric == "replay"
    wanted = set()
    for item in body.examples:
        if item.calls and not workflow:
            raise Conflict("Recorded results require a workflow checkpoint")
        if inputs.plan.order_balance:
            format_order(item.prompt, trained_grades=inputs.plan.order_grades)
        wanted.add(identity(item.prompt))
    folder = inputs.training.parent
    if (
        len(wanted) != len(body.examples)
        or any(identity(row["input"]) in wanted for row in inputs.search + inputs.confirmation)
        or any(identity(row["input"]) in wanted for row in _rows(folder, manifest, filename))
        or any(
            identity(row["task"]["input"] if workflow else row["prompt"]) in wanted
            for row in _rows(folder, manifest, inputs.training.name)
        )
        or any(identity(row.input) in wanted for row in inputs.profile.required_cases or [])
    ):
        raise Conflict("Use distinct new inputs outside the reviewed examples")


def plan_for(service, key, body, synthetic_only, identifier):
    report = FinalTests(service).record(key)
    if not report or report.state != "completed" or report.decision != "improved":
        raise Conflict("Use a checkpoint that improved on its own final test")
    plan, inputs, manifest, filename = prepare(service, key, synthetic_only)
    if plan != report.plan or body.evidence_kind != plan.evidence_kind:
        raise Conflict("Review the checkpoint and use the same kind of data")
    fresh_inputs(inputs, manifest, filename, body)
    return PredictionPlan(
        review_id=identifier,
        checkpoint=plan,
        inputs_sha256=body.fingerprint(),
        calls_per_input=[len(item.calls) for item in body.examples],
        order_balance=inputs.plan.order_balance,
        max_length=inputs.profile.max_length,
        max_completion_length=inputs.profile.max_completion_length,
        timeout_seconds=min(plan.timeout_seconds, MAX_SECONDS),
    ), inputs


def run_worker(service, plan, body, lock):
    from .api import environment

    key = plan.checkpoint.run_id
    try:
        result = subprocess.run(
            [
                os.environ.get("FARADAY_IMPROVEMENT_PYTHON", sys.executable),
                "-P",
                "-m",
                "faraday_compute.improvement.predict_worker",
                str(service.data),
                service.settings.tenant,
                key,
            ],
            input=body.model_dump_json().encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment(service.settings),
            cwd=service.root / key,
            pass_fds=(lock.fileno(),),
            start_new_session=True,
            timeout=plan.timeout_seconds,
            check=True,
        )
        return Predictions.model_validate_json(result.stdout).check(plan)
    except subprocess.TimeoutExpired:
        raise Conflict("Local prediction timed out. Review a smaller batch.") from None
    except (ValueError, OSError, subprocess.SubprocessError):
        raise Conflict(
            "No verified predictions. Check the checkpoint, worker and input length."
        ) from None


class CheckpointPredictions:
    """Keep only expiring approval digests in memory. Never cache prompts or replies."""

    def __init__(self, service):
        self.service = service
        self.lock = Lock()
        self.pending = {}

    def preview(self, key, body, synthetic_only, actor):
        plan, _ = plan_for(self.service, key, body, synthetic_only, uuid4())
        digest = plan.digest()
        with self.lock:
            while len(self.pending) >= 64:
                self.pending.pop(next(iter(self.pending)))
            self.pending[plan.review_id] = (digest, actor, time.monotonic() + REVIEW_SECONDS)
        return {"plan": plan, "prediction_id": digest}

    def predict(self, key, body, synthetic_only, actor):
        with self.service.lock() as lock:
            plan, _ = plan_for(self.service, key, body, synthetic_only, body.review_id)
            with self.lock:
                saved = self.pending.get(body.review_id)
                if (
                    not body.approved
                    or body.approved_prediction_id != plan.digest()
                    or not saved
                    or saved[:2] != (plan.digest(), actor)
                    or time.monotonic() >= saved[2]
                ):
                    raise Conflict("Review these inputs again before predicting")
                del self.pending[body.review_id]
            started = time.monotonic()
            result = run_worker(self.service, plan, body, lock)
            latest, _ = plan_for(self.service, key, body, synthetic_only, body.review_id)
            if latest != plan:
                raise Conflict("The approved checkpoint changed")
            result.seconds = round(time.monotonic() - started, 3)
            return result
