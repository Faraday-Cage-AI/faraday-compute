"""Fit small CPU models on approved training rows and compare on the same dev split."""

import math
import re
from collections import Counter, defaultdict
from dataclasses import asdict
from statistics import median
from time import perf_counter_ns
from typing import Literal

from pydantic import Field, StrictBool, model_validator

from .compute_policy import cloud_only, require_local_compute
from .connectors import strict_json
from .decision_boundaries import INTEGER, find_boundary
from .efficiency import record_cpu
from .evaluator import score_answer
from .learning_models import Contract, Digest
from .local_lora.orders import parse as parse_order
from .record_practice import training_record
from .reviewed_uploads import CONTACT, CONTROL, MARKER
from .source_data import encode
from .store import Conflict
from .trace_redaction import redact

Mode = Literal["records", "labels"]
Method = Literal["field_reader", "word_classifier", "numeric_comparison", "order_tree"]


class TrialRequest(Contract):
    expected_dev_sha256: Digest
    mode: Mode
    approved: StrictBool
    include_examples: StrictBool = False
    probe: str | None = Field(default=None, min_length=1, max_length=4000)

    @model_validator(mode="after")
    def validate_request(self):
        if not self.approved:
            raise ValueError("Review and approve this CPU trial first")
        if self.probe and (
            self.include_examples
            or CONTROL.search(self.probe)
            or CONTACT.search(self.probe)
            or MARKER in self.probe
            or redact(self.probe)[1]
        ):
            raise ValueError("Use a permitted example with no private identifiers")
        return self


class Score(Contract):
    correct: int = Field(strict=True, ge=0)
    p50_ms: float = Field(ge=0, allow_inf_nan=False)
    p95_ms: float = Field(ge=0, allow_inf_nan=False)


class WordingScore(Contract):
    count: int = Field(strict=True, ge=0)
    baseline_correct: int = Field(strict=True, ge=0)
    candidate_correct: int = Field(strict=True, ge=0)


def wording_pattern(text: str):
    """Compare input templates after folding case, whitespace and digit runs."""
    return tuple(re.split(r"\d+", " ".join(text.casefold().split())))


class Result(Contract):
    dataset_id: Digest
    dev_sha256: Digest
    split: Literal["dev"]
    mode: Mode
    method: Method
    evidence_kind: Literal["synthetic", "customer"]
    train: int = Field(strict=True, ge=1, le=1000)
    dev: int = Field(strict=True, ge=1, le=1000)
    test_reserved: int = Field(strict=True, ge=1, le=1000)
    previous_dataset: Digest | None = None
    baseline: Score
    candidate: Score
    new_wording: WordingScore | None
    fixed: int = Field(strict=True, ge=0)
    regressed: int = Field(strict=True, ge=0)
    fit_ms: float = Field(ge=0, allow_inf_nan=False)
    provider_requests: Literal[0]
    retained: Literal[False]

    @model_validator(mode="after")
    def paired(self):
        fresh = self.new_wording
        if (self.method == "word_classifier") != (fresh is not None):
            raise ValueError("Wording scores require a word classifier")
        if fresh and (
            fresh.count > self.dev
            or not 0 <= self.baseline.correct - fresh.baseline_correct <= self.dev - fresh.count
            or not 0 <= self.candidate.correct - fresh.candidate_correct <= self.dev - fresh.count
            or max(fresh.baseline_correct, fresh.candidate_correct) > fresh.count
        ):
            raise ValueError("Invalid development wording counts")
        if (
            (self.mode == "records") != (self.method == "field_reader")
            or self.baseline.correct + self.fixed - self.regressed != self.candidate.correct
            or self.baseline.correct < self.regressed
            or self.baseline.correct + self.fixed > self.dev
            or self.train + self.dev + self.test_reserved > 1000
            or any(s.p95_ms < s.p50_ms for s in (self.baseline, self.candidate))
        ):
            raise ValueError("Invalid CPU comparison")
        return self


def permitted(dataset, settings, profile, synthetic_only):
    """Only supervised, independently reviewed uploads within the current project."""
    if cloud_only():
        return False
    policy = dataset["policy"]
    company = dataset["evidence_kind"] != "synthetic"
    return (
        dataset.get("reviewed_upload") is True
        and not dataset.get("trace_source")
        and "train.dpo.jsonl" not in dataset["files"]
        and len(dataset["sources"]) == 1
        and policy["tenant"] == settings.tenant
        and policy["project"] == (profile.project if profile else "workspace")
        and set(dataset["sources"][0]["policy"]["allowed_uses"]) == {"training", "evaluation"}
        and (not company or not synthetic_only)
        and (
            not profile
            or (
                profile.tenant == settings.tenant
                and (not company or profile.compute.customer_uploads_enabled(settings))
            )
        )
    )


def offer(train, metric):
    # No fitting, model choice or vocabulary discovery on development or final answers.
    if metric == "json_match":
        if all(training_record(t["input"], t["expected"]) for t in train):
            return "records"
    elif metric == "exact_match":
        labels = Counter(t["expected"] for t in train)
        if (
            2 <= len(labels) <= 32
            and len(train) >= 2 * len(labels)
            and all(len(label) <= 64 and "\n" not in label for label in labels)
        ):
            return "labels"
    return None


def _numbers(text):
    """Flat JSON or the two-field formats produced by the synthetic generator."""
    if text.startswith("{"):
        try:
            values = strict_json(text)
        except (RecursionError, ValueError):
            return None
        if not isinstance(values, dict) or not all(type(v) in (str, int) for v in values.values()):
            return None
        return {k: str(v) for k, v in values.items()}
    first, sep, rest = text.partition("\n")
    if sep and (first.startswith("Return ") or not re.search(r"[\d=:,|]", first)):
        text = rest
    fields = {}
    for line in re.split(r"[,|\n]", text):
        match = re.fullmatch(r"([\w .-]{1,80}?)(?:\s*[:=]\s*|\s+)([0-9]{1,9})", line.strip())
        if not match or match[1] in fields:
            return None
        fields[match[1]] = match[2]
    return fields or None


def _fit_order_tree(train):
    """Learn a one-dimensional split per QA grade. No policy text or fixed labels."""
    by_grade = defaultdict(list)
    for row in train:
        order = parse_order(row["input"])
        if order is None:
            return None
        balance = order.stock - order.reserved - order.order
        by_grade[order.qa].append((balance, row["expected"], row["group"]))

    # A leaf needs independent support. Ambiguous boundaries abstain in
    # the gap between observed classes. Conflicting labels get no leaf.
    constants = {}
    boundaries = {}
    for grade, observations in by_grade.items():
        if len({group for _, _, group in observations}) < 2:
            continue
        by_label = defaultdict(list)
        for balance, label, _ in observations:
            by_label[label].append(balance)
        ranges = sorted((min(v), max(v), label) for label, v in by_label.items())
        if len(ranges) == 1:
            low, high, label = ranges[0]
            if low < 0 <= high:
                constants[grade] = label
        elif len(ranges) == 2:
            (_, low, below), (high, _, above) = ranges
            if low < high:
                boundaries[grade] = (low, below, high, above)

    def classify(text):
        order = parse_order(text)
        if order is None:
            return None
        if order.qa not in boundaries:
            return constants.get(order.qa)
        low, below, high, above = boundaries[order.qa]
        balance = order.stock - order.reserved - order.order
        if balance <= low:
            return below
        return above if balance >= high else None

    return classify


def _fit_labels(train):
    labels = [t["expected"] for t in train]
    frequency = Counter(labels)
    majority = min(frequency, key=lambda v: (-frequency[v], v))
    order_tree = _fit_order_tree(train)
    if order_tree is not None:
        return "order_tree", lambda _: majority, order_tree, None
    boundary = find_boundary(
        [_numbers(t["input"]) for t in train], labels, [t["group"] for t in train]
    )
    if boundary:

        def compare(text):
            row = _numbers(text) or {}
            left, right = row.get(boundary.left, ""), row.get(boundary.right, "")
            if not INTEGER.fullmatch(left) or not INTEGER.fullmatch(right):
                return None
            return (
                boundary.above if int(left) >= int(right) + boundary.inclusive else boundary.below
            )

        return "numeric_comparison", lambda _: majority, compare, asdict(boundary)

    # Multinomial naive Bayes with a train-only vocabulary and Laplace smoothing.
    def tokens(text):
        return re.findall(r"\w+", text.casefold())[:256]

    words = defaultdict(Counter)
    vocab = set()
    for t in train:
        terms = tokens(t["input"])
        words[t["expected"]].update(terms)
        vocab.update(terms)
    if not vocab:
        raise Conflict("Add words to your training inputs before trying a label classifier.")
    totals = {y: c.total() + len(vocab) for y, c in words.items()}

    def classify(text):
        terms = [w for w in tokens(text) if w in vocab]

        def score(y):
            return math.log(frequency[y]) + sum(
                math.log((words[y][w] + 1) / totals[y]) for w in terms
            )

        return max(sorted(frequency), key=score)

    return "word_classifier", lambda _: majority, classify, None


def _fit_readers(train):
    examples = [training_record(t["input"], t["expected"]) for t in train]

    def reader(context):
        weights = record_cpu.fit(examples, field_context=context)

        def predict(text):
            try:
                result = record_cpu.predict(text, weights)
            except ValueError:
                return None
            return encode(result).decode() if result is not None else None

        return predict

    return "field_reader", reader(False), reader(True), None


def _score(hits, durations):
    ms = sorted(n / 1_000_000 for n in durations)
    return Score(correct=hits, p50_ms=median(ms), p95_ms=ms[math.ceil(len(ms) * 0.95) - 1])


def _validate_new_cases(rows, baseline, candidate, metric, details):
    """Run after fit. Return paired results without changing any persisted split."""
    outcomes = []
    for row in rows:
        before, after = baseline(row.prompt), candidate(row.prompt)
        outcomes.append(
            {
                "input": row.prompt,
                "expected": row.answer,
                "baseline": before,
                "candidate": after,
                "baseline_correct": before is not None and score_answer(before, row.answer, metric),
                "candidate_correct": after is not None and score_answer(after, row.answer, metric),
            }
        )
    return {
        "count": len(outcomes),
        "before": sum(c["baseline_correct"] for c in outcomes),
        "after": sum(c["candidate_correct"] for c in outcomes),
        "fixed": sum(not c["baseline_correct"] and c["candidate_correct"] for c in outcomes),
        "regressed": sum(c["baseline_correct"] and not c["candidate_correct"] for c in outcomes),
        **({"outcomes": outcomes} if details else {}),
    }


def run(scratch, package, spec: TrialRequest, previous=None, *, additions=(), checks=()):
    """The development prompts and references are loaded after both models are fitted."""
    require_local_compute()
    if spec.expected_dev_sha256 != package["files"]["dev.tasks.jsonl"]:
        raise Conflict("Development examples changed. Check the dataset again.")
    train = scratch.artifacts.tasks(package["id"], "train")
    if spec.mode != offer(train, package["metric"]):
        raise Conflict("Check the dataset for a supported CPU trial.")
    start = perf_counter_ns()
    method, baseline, candidate, rule = (_fit_readers if spec.mode == "records" else _fit_labels)(
        train
    )
    fit_ms = (perf_counter_ns() - start) / 1_000_000
    if previous is not None:
        if any(
            previous["files"][f"{split}.tasks.jsonl"] != package["files"][f"{split}.tasks.jsonl"]
            for split in ("dev", "test")
        ):
            raise Conflict("Holdout changed. Check both dataset versions.")
        old = scratch.artifacts.tasks(previous["id"], "train")
        if offer(old, package["metric"]) != spec.mode:
            raise Conflict("The previous version used a different training method.")
        before, _, baseline, _ = (_fit_readers if spec.mode == "records" else _fit_labels)(old)
        if before != method:
            raise Conflict("These examples change the model type. Review the labels and fields.")
    if spec.probe:
        # Reconstruct from the same immutable training rows without retaining weights or
        # returning any source cases. A manual input never contributes to evaluation.
        return {
            "dataset_id": package["dataset_id"],
            "dev_sha256": spec.expected_dev_sha256,
            "mode": spec.mode,
            "method": method,
            "provider_requests": 0,
            "retained": False,
            "previous_dataset": previous["dataset_id"] if previous else None,
            "prediction": {"baseline": baseline(spec.probe), "candidate": candidate(spec.probe)},
        }
    dev = scratch.artifacts.tasks(package["id"], "dev")
    # Diagnostic only. No template or development label affects the fitted models.
    patterns = {wording_pattern(t["input"]) for t in train} if method == "word_classifier" else None
    fresh = (
        WordingScore(count=0, baseline_correct=0, candidate_correct=0)
        if patterns is not None
        else None
    )
    times = [[], []]
    hits = [0, 0]
    fixed = regressed = 0
    examples = []
    for index, task in enumerate(dev):
        predictions = [None, None]
        correct = [False, False]
        for i in (0, 1) if index % 2 == 0 else (1, 0):
            predict = (baseline, candidate)[i]
            start = perf_counter_ns()
            answer = predict(task["input"])
            times[i].append(perf_counter_ns() - start)
            predictions[i] = answer
            correct[i] = answer is not None and score_answer(
                answer, task["expected"], task["metric"]
            )
            hits[i] += correct[i]
        fixed += correct[1] and not correct[0]
        regressed += correct[0] and not correct[1]
        novel = wording_pattern(task["input"]) not in patterns if patterns is not None else None
        if novel and fresh is not None:
            fresh.count += 1
            fresh.baseline_correct += correct[0]
            fresh.candidate_correct += correct[1]
        if spec.include_examples:
            examples.append(
                dict(
                    input=task["input"],
                    new_wording=novel,
                    expected=task["expected"],
                    baseline=predictions[0],
                    candidate=predictions[1],
                    baseline_correct=correct[0],
                    candidate_correct=correct[1],
                )
            )
    result = Result(
        dataset_id=package["dataset_id"],
        dev_sha256=spec.expected_dev_sha256,
        split="dev",
        mode=spec.mode,
        method=method,
        evidence_kind=package["evidence_kind"],
        train=len(train),
        dev=len(dev),
        test_reserved=package["counts"]["test"],
        previous_dataset=previous["dataset_id"] if previous else None,
        baseline=_score(hits[0], times[0]),
        candidate=_score(hits[1], times[1]),
        new_wording=fresh,
        fixed=fixed,
        regressed=regressed,
        fit_ms=fit_ms,
        provider_requests=0,
        retained=False,
    ).model_dump()
    if checks:
        result["validation"] = _validate_new_cases(
            checks, baseline, candidate, package["metric"], spec.include_examples
        )
    if additions:
        result["practice"] = [
            sum(
                (answer := fn(r.prompt)) is not None
                and score_answer(answer, r.answer, package["metric"])
                for r in additions
            )
            for fn in (baseline, candidate)
        ]
    if spec.include_examples:
        result["examples"] = examples
        if method in ("word_classifier", "order_tree"):
            result["labels"] = sorted({row["expected"] for row in train})
        if rule:
            result["rule"] = rule
    return result
