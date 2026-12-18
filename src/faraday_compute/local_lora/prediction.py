"""Compare fresh inputs in one local worker without a persistent endpoint or prompt journal."""

import subprocess
import tempfile
import time
from typing import Annotated, Literal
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
MAX_PROBES = 8
MAX_CASES = 64
Prompt = Annotated[str, Field(min_length=1, max_length=MAX_PROMPT)]


class Probe(Contract):
    approved: StrictBool
    adapter_sha256: Digest
    prompt: Prompt | Annotated[list[Prompt], Field(min_length=2, max_length=MAX_PROBES)]


class Case(Contract):
    prompt: Prompt
    expected: str = Field(min_length=1, max_length=MAX_LABEL)


class Evaluation(Contract):
    approved: StrictBool
    adapter_sha256: Digest
    cases: list[Case] = Field(min_length=1, max_length=MAX_CASES)

    @property
    def case_digest(self):
        return digest(encode([[c.prompt, c.expected] for c in self.cases]))


class InferenceInput(Contract):
    # Evaluation targets never cross the worker boundary.
    evaluate: StrictBool = False
    adapter_sha256: Digest
    prompts: list[Prompt] = Field(min_length=1, max_length=MAX_CASES)
    labels: tuple[str, ...] = Field(min_length=2, max_length=32)


class Answers(Contract):
    base: Choice
    tuned: Choice


class WorkerOutput(Contract):
    predictions: list[Answers] = Field(min_length=1, max_length=MAX_CASES)


class Label(Contract):
    label: str | None = Field(max_length=MAX_LABEL)
    ms: float = Field(strict=True, ge=0, le=DEADLINE * 1000, allow_inf_nan=False)


class Pair(Contract):
    base: Label
    tuned: Label


class Receipt(Contract):
    run_id: UUID
    dataset_id: Digest
    adapter_sha256: Digest
    seconds: float = Field(strict=True, ge=0, allow_inf_nan=False)
    retained: Literal[False] = False
    provider_requests: Literal[0] = 0


class PredictionReceipt(Receipt):
    base: Label
    tuned: Label


class BatchReceipt(Receipt):
    predictions: list[Pair] = Field(min_length=2, max_length=MAX_PROBES)


class Scores(Contract):
    base_correct: int = Field(strict=True, ge=0, le=MAX_CASES)
    tuned_correct: int = Field(strict=True, ge=0, le=MAX_CASES)
    fixed: int = Field(strict=True, ge=0, le=MAX_CASES)
    regressions: int = Field(strict=True, ge=0, le=MAX_CASES)


def grade(cases, pairs):
    base = tuned = fixed = regressions = 0
    for case, pair in zip(cases, pairs, strict=True):
        before = pair.base.label == case.expected
        after = pair.tuned.label == case.expected
        base += before
        tuned += after
        fixed += after and not before
        regressions += before and not after
    return Scores(base_correct=base, tuned_correct=tuned, fixed=fixed, regressions=regressions)


class EvaluationReceipt(Receipt):
    cases_sha256: Digest
    scores: Scores
    predictions: list[Pair] = Field(min_length=1, max_length=MAX_CASES)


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
        return WorkerOutput.model_validate_json(outputs.read(16384)).predictions


def predict(trial, identifier, body):
    evaluation = isinstance(body, Evaluation)
    if evaluation:
        prompts = [case.prompt for case in body.cases]
    else:
        prompts = [body.prompt] if isinstance(body.prompt, str) else body.prompt
    if not body.approved or any(
        not valid_prompt(text)
        or CONTACT.search(text)
        or CONTROL.search(text)
        or MARKER in text
        or redact(text)[1]
        for text in prompts
    ):
        raise Conflict(
            "Approve short inputs without contact details, credentials or special tokens."
        )
    identities = {digest(normalize(text).encode()) for text in prompts}
    if len(identities) != len(prompts):
        raise Conflict("Remove duplicate inputs before comparing.")
    started = time.monotonic()
    with gpu_lease(trial.gpu_root) as lease:
        with trial.lock:
            history = trial._history()
            models = trial._models(history, trial._plan())
            selected = models and models.find(identifier)
            if not trial._ready() or trial.process or not selected:
                raise Conflict("Refresh the dataset and choose a verified model.")
            if not evaluation and selected is not models.active:
                raise Conflict("Select this model before using it for predictions.")
            plan, report = selected.plan, selected.result
            if report["adapter_sha256"] != body.adapter_sha256:
                raise Conflict("This adapter changed. Reopen the saved run.")
            # Block a pasted example from any existing split, including reserved tests.
            # A file used to compare the two adapters must be independent of both.
            if identities & plan.known_inputs or (
                evaluation
                and models.earlier
                and any(identities & m.plan.known_inputs for m in (models.latest, models.earlier))
            ):
                raise Conflict("Use a new input outside the saved dataset.")
            if evaluation:
                codes = set(plan.codes)
                for index, case in enumerate(body.cases, 1):
                    if case.expected not in codes:
                        raise Conflict(f"Use an original training label for case {index}.")
            payload = InferenceInput(
                evaluate=evaluation,
                adapter_sha256=body.adapter_sha256,
                prompts=prompts,
                labels=plan.batch.labels,
            )
        answers = invoke(trial.python, trial.root / identifier.hex, lease, payload)
        with trial.lock:
            # Permissions and files must still match when returning the answer.
            history = trial._history()
            checked = trial._models(history, trial._plan())
            if not checked or models.review() != checked.review():
                raise Conflict("Reopen the latest approved run before predicting.")

        def label(choice):
            if choice.index is not None and choice.index >= len(payload.labels):
                raise ValueError("Unexpected prediction")
            return Label(
                label=plan.codes[choice.index] if choice.index is not None else None,
                ms=choice.ms,
            )

        if len(answers) != len(prompts):
            raise ValueError("Incomplete prediction set")
        pairs = [Pair(base=label(item.base), tuned=label(item.tuned)) for item in answers]
        metadata = dict(
            run_id=identifier,
            dataset_id=trial.dataset,
            adapter_sha256=body.adapter_sha256,
            seconds=round(time.monotonic() - started, 3),
        )
        if evaluation:
            return EvaluationReceipt(
                **metadata,
                cases_sha256=body.case_digest,
                predictions=pairs,
                scores=grade(body.cases, pairs),
            )
        if isinstance(body.prompt, str):
            return PredictionReceipt(**metadata, base=pairs[0].base, tuned=pairs[0].tuned)
        return BatchReceipt(**metadata, predictions=pairs)
