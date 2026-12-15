"""Offline example baseline. Select a measure, then read a fresh dated result."""

import json
import math
import re
from collections import defaultdict
from pathlib import Path
from time import perf_counter

from .company_example import DATES, MEASURES, company_example
from .environment_data import EnvironmentStore
from .environment_runtime import ReplaySession


def _question(text):
    match = re.fullmatch(
        r"Company ([0-9]+) as of (\d{4}-\d{2}-\d{2})\. (.*) Return only the whole number\.",
        text,
    )
    if not match or match[2] not in DATES:
        raise ValueError("Expected a dated fictional company question")
    return match.groups()


def _cosines(encoder_dir: Path):
    if not encoder_dir.is_dir():
        raise ValueError("Supply a trusted local sentence encoder directory")
    try:
        import torch
        from transformers import AutoModel, AutoTokenizer
    except ImportError:
        raise ValueError("Install the training extra to use the offline encoder") from None

    from .header_similarity import HeaderSimilarity

    options = {"local_files_only": True, "trust_remote_code": False}
    model = (
        AutoModel.from_pretrained(encoder_dir, use_safetensors=True, use_kernels=False, **options)
        .float()
        .eval()
        .requires_grad_(False)
    )
    tokenizer = AutoTokenizer.from_pretrained(encoder_dir, **options)
    encoder = HeaderSimilarity(model, tokenizer, 1.0)

    @torch.inference_mode()
    def compare(questions, examples):
        return (encoder._encode(questions) @ encoder._encode(examples).T).tolist()

    return compare


def select_measures(training, prompts, compare):
    """Compare just the question text with distinct synthetic training phrases."""
    examples = {}
    for row in training:
        question = _question(row["input"])[2]
        label = row["calls"][0]["arguments"]["metric"]
        if label not in MEASURES or examples.setdefault(question, label) != label:
            raise ValueError("Inconsistent synthetic measure")
    if set(examples.values()) != set(MEASURES):
        raise ValueError("Each measure needs examples")
    questions = [_question(prompt)[2] for prompt in prompts]
    unique = list(dict.fromkeys(questions))
    if examples.keys() & set(unique):
        raise ValueError("Keep evaluation questions out of training")
    # The decision may repeat over time. The retrieved value must never be reused.
    selected = {}
    for q, scores in zip(unique, compare(unique, list(examples)), strict=True):
        groups = defaultdict(list)
        for name, score in zip(examples.values(), scores, strict=True):
            if not math.isfinite(score):
                raise ValueError("Invalid encoder score")
            groups[name].append(score)
        ranked = sorted((sum(v) / len(v), k) for k, v in groups.items())
        selected[q] = ranked[-1][1] if ranked[-1][0] > ranked[-2][0] else None
    return [selected[q] for q in questions]


def evaluate_company(training, cases, compare):
    """Grade through the recorded tool path. Count missing or invalid selections as misses."""
    if {row["group"] for row in training} & {row["group"] for row in cases}:
        raise ValueError("Keep evaluation companies separate")
    prompts = [task["input"] for task in cases]
    started = perf_counter()
    guesses = select_measures(training, prompts, compare)
    chosen = perf_counter()
    observed = defaultdict(dict)
    passed = 0
    for task, metric in zip(cases, guesses, strict=True):
        company, date, question = _question(task["input"])
        observations = observed[company, question]
        if date in observations:
            raise ValueError("Duplicate dated question")
        observations[date] = task["expected"]
        if metric is None:
            continue
        session = ReplaySession(task)
        step = session.step(
            {"tool": "company.measure", "arguments": {"metric": metric, "as_of": date}}
        )
        if step["terminated"]:
            continue
        result = json.loads(step["observation"])
        if result["as_of"] != date:
            raise ValueError("Recorded result has the wrong snapshot date")
        session.step({"final": str(result["value"])})
        passed += int(session.reward)
    if any(set(points) != set(DATES) for points in observed.values()):
        raise ValueError("Each company question needs both snapshots")
    return {
        "correct": passed,
        "attempted": len(cases),
        "distinct_questions": len({_question(q)[2] for q in prompts}),
        "paired_questions": len(observed),
        "changed_reference_answers": sum(len(set(x.values())) > 1 for x in observed.values()),
        "selection_seconds": chosen - started,
        "total_seconds": perf_counter() - started,
    }


def local_baseline(encoder_dir: Path) -> dict:
    """For the generated example only. No uploaded files or endpoint credentials."""
    meta, files = EnvironmentStore.prepare_environment(
        *company_example("synthetic", "company-example")
    )

    def records(split):
        return [json.loads(line) for line in files[f"{split}.tasks.jsonl"].splitlines()]

    started = perf_counter()
    compare = _cosines(encoder_dir)
    load_seconds = perf_counter() - started
    train = records("train")
    return {
        "source_sha256": meta["source_sha256"],
        "load_seconds": load_seconds,
        "protocol": "local-measure-selection-v1",
        "splits": {
            split: evaluate_company(train, records(split), compare) for split in ("dev", "test")
        },
    }
