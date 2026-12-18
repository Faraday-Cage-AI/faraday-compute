"""Compare fresh inputs in one local worker without a persistent endpoint or prompt journal."""

import subprocess
import tempfile
import time
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_serializer, model_validator

from ..learning_models import Contract, Digest
from ..reviewed_uploads import CONTACT, CONTROL, MARKER, redact
from ..source_data import encode, normalize
from ..store import Conflict
from . import orders
from .issues import LocalWorkerConflict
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
    compare_to: Digest | None = Field(
        default=None,
        description="Use review.sha256 with the latest run to score both saved models in one load.",
    )

    @property
    def case_digest(self):
        return digest(encode([[c.prompt, c.expected] for c in self.cases]))


class InferenceInput(Contract):
    # Evaluation targets never cross the worker boundary.
    evaluate: StrictBool = False
    adapter_sha256: Digest
    prompts: list[Prompt] = Field(min_length=1, max_length=MAX_CASES)
    labels: tuple[str, ...] = Field(min_length=2, max_length=32)


class EarlierInput(Contract):
    run_id: UUID
    adapter_sha256: Digest
    labels: tuple[str, ...] = Field(min_length=2, max_length=32)


class DifferentInputs(EarlierInput):
    prompts: list[Prompt] = Field(min_length=1, max_length=MAX_CASES)


class PairedInput(InferenceInput):
    # This is an operator-created message. Clients cannot supply a path or vocabulary.
    evaluate: Literal[True]
    earlier: EarlierInput | DifferentInputs


class Answers(Contract):
    base: Choice
    tuned: Choice


class WorkerOutput(Contract):
    predictions: list[Answers] = Field(min_length=1, max_length=MAX_CASES)


class PairedOutput(WorkerOutput):
    earlier: list[Answers] = Field(min_length=1, max_length=MAX_CASES)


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
    review_qa: list[Annotated[int, Field(strict=True, ge=1, le=MAX_CASES)]] = Field(
        default_factory=list, max_length=MAX_CASES
    )

    @model_validator(mode="after")
    def validate_review(self):
        if self.review_qa:
            count = len(self.predictions) if hasattr(self, "predictions") else 1
            if self.review_qa != sorted(set(self.review_qa)) or self.review_qa[-1] > count:
                raise ValueError("Unexpected QA review positions.")
        return self

    @model_serializer(mode="wrap")
    def receipt(self, handler):
        data = handler(self)
        if not self.review_qa:
            data.pop("review_qa", None)
        return data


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


class PairedReceipt(Contract):
    # Both receipts report the same total wall time so each remains independently usable.
    review_sha256: Digest
    earlier: EvaluationReceipt
    latest: EvaluationReceipt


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
            pin=digest(encode(request.model_dump(mode="json"))),
            prediction_fd=outputs.fileno(),
        )
        try:
            if process.wait(timeout=DEADLINE) != 0:
                raise Conflict("Could not run local inference. Check the adapter and cached model.")
        except subprocess.TimeoutExpired:
            stop_worker(process)
            raise LocalWorkerConflict("prediction_timeout") from None
        outputs.seek(0)
        raw = outputs.read(32769)
        if len(raw) > 32768:
            raise ValueError("Oversized worker response")
        if isinstance(request, PairedInput):
            return PairedOutput.model_validate_json(raw)
        return WorkerOutput.model_validate_json(raw).predictions


def decode(plan, answers, count):
    codes = plan.codes

    def label(choice):
        if choice.index is not None and choice.index >= len(codes):
            raise ValueError("Unexpected prediction")
        return Label(
            label=codes[choice.index] if choice.index is not None else None,
            ms=choice.ms,
        )

    if len(answers) != count:
        raise ValueError("Incomplete prediction set")
    return [Pair(base=label(item.base), tuned=label(item.tuned)) for item in answers]


def score(dataset, body, saved, answers, seconds):
    pairs = decode(saved.plan, answers, len(body.cases))
    return EvaluationReceipt(
        dataset_id=dataset,
        run_id=saved.identifier,
        adapter_sha256=saved.result["adapter_sha256"],
        seconds=seconds,
        cases_sha256=body.case_digest,
        predictions=pairs,
        scores=grade(body.cases, pairs),
        review_qa=saved.plan.review_qa([c.prompt for c in body.cases]),
    )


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
    raw = {digest(normalize(text).encode()) for text in prompts}
    identities = {orders.identity(text) for text in prompts}
    if len(identities) != len(prompts) or len(raw) != len(prompts):
        raise Conflict("Remove duplicate inputs before comparing.")
    identities.update(raw)

    def inputs(model):
        if model.plan.batch.order_balance:
            return [orders.format_order(q) for q in prompts]
        return prompts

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
                prompts=inputs(selected),
                labels=plan.batch.labels,
            )
            if evaluation and body.compare_to is not None:
                earlier = models.earlier
                if (
                    not earlier
                    or selected is not models.latest
                    or body.compare_to != models.review().sha256
                    or set(earlier.plan.codes) != codes
                ):
                    raise Conflict("Refresh the model pair and score the latest run.")
                prior = EarlierInput(
                    run_id=earlier.identifier,
                    adapter_sha256=earlier.result["adapter_sha256"],
                    labels=earlier.plan.batch.labels,
                )
                earlier_prompts = inputs(earlier)
                if earlier_prompts != payload.prompts:
                    prior = DifferentInputs(**prior.model_dump(), prompts=earlier_prompts)
                payload = PairedInput(**payload.model_dump(), earlier=prior)
        answers = invoke(trial.python, trial.root / identifier.hex, lease, payload)
        with trial.lock:
            # Permissions and files must still match when returning the answer.
            history = trial._history()
            checked = trial._models(history, trial._plan())
            if not checked or models.review() != checked.review():
                raise Conflict("Reopen the latest approved run before predicting.")

        seconds = round(time.monotonic() - started, 3)
        if isinstance(payload, PairedInput):
            if not isinstance(answers, PairedOutput):
                raise ValueError("Incomplete comparison")
            return PairedReceipt(
                review_sha256=body.compare_to,
                earlier=score(trial.dataset, body, earlier, answers.earlier, seconds),
                latest=score(trial.dataset, body, selected, answers.predictions, seconds),
            )
        if evaluation:
            return score(trial.dataset, body, selected, answers, seconds)
        pairs = decode(plan, answers, len(prompts))
        metadata = dict(
            run_id=identifier,
            dataset_id=trial.dataset,
            adapter_sha256=body.adapter_sha256,
            review_qa=plan.review_qa(prompts),
            seconds=seconds,
        )
        if isinstance(body.prompt, str):
            return PredictionReceipt(**metadata, base=pairs[0].base, tuned=pairs[0].tuned)
        return BatchReceipt(**metadata, predictions=pairs)
