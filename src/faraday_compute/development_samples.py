"""Approved development probes for managed SFT, isolated from evaluation and export."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from cryptography.fernet import Fernet, InvalidToken
from pydantic import Field, StrictBool, model_validator

from .connectors import strict_json
from .data import read_dataset
from .evaluator import score_answer
from .learning_models import Digest
from .managed_files import ManagedFiles, read_file, write_once
from .models import StrictModel
from .source_data import encode, sha
from .store import Conflict

INPUT = "development.json"
OUTPUT = "development.fernet"
MAX_PROMPTS = 3
MAX_ROUNDS = 8
MAX_TOKENS = 24
Interval = Annotated[int, Field(strict=True, ge=1, le=9999)]
Prompt = Annotated[str, Field(strict=True, min_length=1, max_length=8192)]


def schedule(steps, every):
    if not 1 <= (steps - 1) // every <= MAX_ROUNDS:
        raise ValueError("Choose an interval with 1 to 8 checks before the final step")
    return list(range(every, steps, every))


class Plan(StrictModel):
    split: Literal["dev"] = "dev"
    intermediate: Literal[True] = True
    separate_worker: Literal[False] = False
    delivery: Literal["after_training", "during_training"]
    dev_sha256: Digest
    every_steps: Interval
    steps: list[Interval] = Field(min_length=1, max_length=MAX_ROUNDS)
    prompts: int = Field(strict=True, ge=1, le=MAX_PROMPTS)
    max_new_tokens: int = Field(strict=True, ge=1, le=MAX_TOKENS)
    max_output_tokens: int = Field(strict=True, ge=1, le=MAX_TOKENS * MAX_PROMPTS * MAX_ROUNDS)

    @model_validator(mode="after")
    def limits(self):
        if self.steps != [
            self.every_steps * i for i in range(1, len(self.steps) + 1)
        ] or self.max_output_tokens != self.max_new_tokens * self.prompts * len(self.steps):
            raise ValueError("Development sample limits changed")
        return self


def selection(files, source, recipe):
    """Read on the operator. Neither expected answers nor test rows go to the worker."""
    if source["kind"] != "datasets" or recipe["method"] != "sft":
        raise Conflict("Development samples require a reviewed text dataset and SFT")
    identifier = source["id"]
    manifest = files.sources.load("datasets", identifier)
    root = files.sources._folder("datasets", identifier)

    def read(name, kind):
        return read_dataset(root / name, kind, manifest["files"][name])[0]

    def key(prompt):
        return " ".join(prompt.split()).casefold()

    dev = read("dev.eval.jsonl", "evaluation")
    cases = dev[:MAX_PROMPTS]
    if len(dev) != source["counts"]["dev"] or any(len(c["input"]) > 8192 for c in cases):
        raise Conflict("Check the development split and use prompts up to 8,192 characters")
    # Reject repeated prompts even if assigned different case IDs or business groups.
    selected = {key(c["input"]) for c in cases}
    if (
        len(selected) != len(cases)
        or any(key(row["prompt"]) in selected for row in read(source["file"], "sft"))
        or any(key(row["input"]) in selected for row in read("test.eval.jsonl", "evaluation"))
    ):
        raise Conflict("Keep development prompts separate from training and final tests")
    every = recipe["sample_every_steps"]
    steps = schedule(recipe["max_steps"], every)
    limit = min(recipe["max_length"] // 2, MAX_TOKENS)
    plan = Plan(
        delivery="after_training"
        if files.profile.compute.backend == "aws-sagemaker"
        else "during_training",
        dev_sha256=manifest["files"]["dev.eval.jsonl"],
        every_steps=every,
        steps=steps,
        prompts=len(cases),
        max_new_tokens=limit,
        max_output_tokens=len(steps) * len(cases) * limit,
    )
    return plan.model_dump(mode="json"), cases


class DevelopmentInput(StrictModel):
    run_id: str = Field(pattern="^[a-f0-9]{32}$")
    plan: Plan
    prompts: list[Prompt] = Field(min_length=1, max_length=MAX_PROMPTS)
    expires_at: int = Field(strict=True, gt=0)
    key: str = Field(repr=False, min_length=44, max_length=44)


def _input(files, run, plan, cases, *, create=False):
    if plan != run["workflow"].get("development_samples"):
        raise Conflict("The development split changed. Review the run again.")
    path = files.folder(run["id"]) / "inputs" / INPUT
    # An isolated worker has no operator credentials. Its sampling permission
    # ends no later than one training allowance after the run was approved.
    deadline = (
        int(datetime.fromisoformat(run["created_at"]).timestamp())
        + run["request"]["training_timeout_seconds"]
    )
    expected = dict(
        run_id=run["id"], plan=plan, prompts=[c["input"] for c in cases], expires_at=deadline
    )
    if create and not path.exists():
        # Only this run's input channel has the key, never the model archive.
        write_once(path, encode(dict(**expected, key=Fernet.generate_key().decode("ascii"))), 0o400)
    raw = read_file(path)
    data = DevelopmentInput.model_validate(strict_json(raw.decode()))
    if data.model_dump(exclude={"key"}) != expected:
        raise Conflict("The development input changed")
    return data, sha(raw)


def stage(files, run):
    plan, cases = selection(files, run["source"], run["request"]["recipe"])
    return _input(files, run, plan, cases, create=True)[1]


def worker_input(config, binding):
    every = config.get("sample_every_steps")
    digest = config.get("development_sha256")
    if every is None and digest is None:
        return None
    if not binding or binding.method != "sft" or type(every) is not int or every < 1:
        raise ValueError("Sampling requires a bound SFT job")
    raw = read_file(Path(config["dataset_path"]).with_name(INPUT))
    if sha(raw) != digest:
        raise ValueError("Development input does not match the reviewed run")
    data = DevelopmentInput.model_validate(strict_json(raw.decode()))
    if (
        data.run_id != binding.run_id
        or data.plan.every_steps != every
        or data.plan.steps != schedule(binding.max_steps, every)
        or data.plan.prompts != len(data.prompts)
        or data.plan.max_new_tokens > config["max_length"] // 2
    ):
        raise ValueError("Development schedule does not match the reviewed run")
    return data


class Answer(StrictModel):
    text: str = Field(strict=True, max_length=8192)
    tokens: int = Field(strict=True, ge=1, le=MAX_TOKENS)
    at_limit: StrictBool


class Round(StrictModel):
    step: Interval
    answers: list[Answer] = Field(min_length=1, max_length=MAX_PROMPTS)


class Report(StrictModel):
    contract_sha256: Digest
    rounds: list[Round] = Field(max_length=MAX_ROUNDS)
    state: Literal["running", "complete", "expired", "context_limit", "interrupted"]


def _verified_rounds(folder, data, binding):
    try:
        encrypted = read_file(folder / OUTPUT, 2 * 1024**2)
    except FileNotFoundError:
        return None
    raw = Fernet(data.key).decrypt(encrypted)
    report = Report.model_validate(strict_json(raw.decode()))
    plan = data.plan
    if (
        report.contract_sha256 != binding["contract_sha256"]
        or [r.step for r in report.rounds] != plan.steps[: len(report.rounds)]
        or (report.state == "complete") != (len(report.rounds) == len(plan.steps))
        or any(
            len(r.answers) != plan.prompts or any(a.tokens > plan.max_new_tokens for a in r.answers)
            for r in report.rounds
        )
    ):
        raise Conflict("Development results do not match the reviewed run")
    return report


def _allowed(runs, identifier):
    run = runs.journal.get(identifier)
    if (
        "serving_from" in run
        or not (run.get("workflow") or {}).get("development_samples")
        or run["stop_requested"]
        or run["phase"] in {"stopping", "attention", "failed"}
    ):
        raise Conflict("This run has no accessible development samples")
    profile = runs.artifact_access(run)
    return run, ManagedFiles(runs.settings, profile)


def results(runs, identifier, *, include_text=False):
    run, files = _allowed(runs, identifier)
    plan, cases = selection(files, run["source"], run["request"]["recipe"])
    if run["workflow"]["development_samples"] != plan:
        raise Conflict("Development plan changed")
    ready = run["result"].get("training_input")
    state = "pending" if run["phase"] in {"queued", "staging", "training"} else "unavailable"
    rows = []
    if ready:
        try:
            data, digest = _input(files, run, plan, cases)
            if digest != ready["development_sha256"]:
                raise Conflict("Development input changed")
            report = _verified_rounds(files.folder(identifier) / "output", data, ready["binding"])
        except (OSError, ValueError, KeyError, InvalidToken, RecursionError):
            raise Conflict("Could not verify development samples. Check this run again.") from None
        if report:
            state = report.state
            if state == "running" and run["phase"] != "training":
                state = "interrupted"
            for r in report.rounds:
                answers = []
                for case, item in zip(cases, r.answers, strict=True):
                    matched = score_answer(
                        item.text, case["expected"], run["request"]["evaluation"]["metric"]
                    )
                    answers.append(
                        dict(
                            tokens=item.tokens,
                            at_limit=item.at_limit,
                            matched=matched,
                            **({"text": item.text} if include_text else {}),
                        )
                    )
                rows.append(dict(step=r.step, answers=answers))
    current, _ = _allowed(runs, identifier)
    if current["revision"] != run["revision"] and current["result"].get("training_input") != ready:
        raise Conflict("Run changed. Check the samples again.")
    return dict(
        run_id=identifier,
        state=state,
        plan=plan,
        rounds=rows,
        **({"prompts": [c["input"] for c in cases]} if include_text and rows else {}),
    )
