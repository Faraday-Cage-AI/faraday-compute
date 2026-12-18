"""One fresh input, two local predictions. No persistent endpoint or prompt journal."""

import subprocess
import tempfile
import time
from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool

from ..learning_models import Contract, Digest
from ..reviewed_uploads import CONTACT, CONTROL, MARKER, redact
from ..source_data import encode, normalize
from ..store import Conflict
from .recipe import digest
from .reviewed import MAX_LABEL, MAX_PROMPT, Choice, valid_prompt
from .runs import gpu_lease, start_worker, stop_worker

DEADLINE = 60


class Probe(Contract):
    approved: StrictBool
    adapter_sha256: Digest
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT)


class InferenceInput(Contract):
    adapter_sha256: Digest
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT)
    labels: tuple[str, ...] = Field(min_length=2, max_length=32)


class Answers(Contract):
    base: Choice
    tuned: Choice


class Label(Contract):
    label: str | None = Field(max_length=MAX_LABEL)
    ms: float = Field(strict=True, ge=0, le=DEADLINE * 1000, allow_inf_nan=False)


class PredictionReceipt(Contract):
    run_id: UUID
    dataset_id: Digest
    adapter_sha256: Digest
    base: Label
    tuned: Label
    seconds: float = Field(ge=0, allow_inf_nan=False)
    retained: Literal[False] = False
    provider_requests: Literal[0] = 0


def invoke(python, directory, lease, request):
    with (
        tempfile.TemporaryFile(dir=directory) as inputs,
        tempfile.TemporaryFile(dir=directory) as outputs,
    ):
        inputs.write(request.model_dump_json().encode())
        inputs.seek(0)
        process = start_worker(
            python,
            directory,
            lease,
            payload=inputs.fileno(),
            pin=digest(encode(request.model_dump())),
            prediction_fd=outputs.fileno(),
        )
        try:
            if process.wait(timeout=DEADLINE) != 0:
                raise Conflict("Could not run local inference. Check the adapter and cached model.")
        except subprocess.TimeoutExpired:
            stop_worker(process)
            raise Conflict("Local prediction timed out. No retry was started.") from None
        outputs.seek(0)
        return Answers.model_validate_json(outputs.read(4096))


def predict(trial, identifier, body):
    if (
        not body.approved
        or not valid_prompt(body.prompt)
        or (
            CONTACT.search(body.prompt)
            or CONTROL.search(body.prompt)
            or MARKER in body.prompt
            or redact(body.prompt)[1]
        )
    ):
        raise Conflict(
            "Approve a short input without contact details, credentials or special tokens."
        )
    started = time.monotonic()
    with gpu_lease(trial.gpu_root) as lease:
        with trial.lock:
            if not trial._ready() or trial.process or trial._history().result_id != identifier:
                raise Conflict("Refresh the dataset and choose the latest completed run.")
            plan = trial._plan()
            report, _ = trial._verified(identifier, plan)
            if report["adapter_sha256"] != body.adapter_sha256:
                raise Conflict("This adapter changed. Reopen the saved run.")
            # Block a pasted example from any existing split, including reserved tests.
            if digest(normalize(body.prompt).encode()) in plan.known_inputs:
                raise Conflict("Use a new input outside the saved dataset.")
            payload = InferenceInput(
                adapter_sha256=body.adapter_sha256, prompt=body.prompt, labels=plan.batch.labels
            )
        answers = invoke(trial.python, trial.root / identifier.hex, lease, payload)
        with trial.lock:
            # Permissions and files must still match when returning the answer.
            if (
                trial._history().result_id != identifier
                or trial._verified(identifier, trial._plan())[0]["adapter_sha256"]
                != body.adapter_sha256
            ):
                raise Conflict("Reopen the latest approved run before predicting.")

        def label(choice):
            if choice.index is not None and choice.index >= len(payload.labels):
                raise ValueError("Unexpected prediction")
            return Label(
                label=payload.labels[choice.index] if choice.index is not None else None,
                ms=choice.ms,
            )

        return PredictionReceipt(
            run_id=identifier,
            dataset_id=trial.dataset,
            adapter_sha256=body.adapter_sha256,
            base=label(answers.base),
            tuned=label(answers.tuned),
            seconds=round(time.monotonic() - started, 3),
        )
