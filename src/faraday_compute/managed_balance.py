"""Validate both pinned files before reserving compute for a balance-aware SFT run."""

from .data import read_dataset
from .evaluator import load_cases
from .local_lora.orders import require_order
from .model_snapshot import plain_path
from .order_practice import order_decision
from .store import Conflict


def review_balance(runs, source, config, check, held_out):
    aws = runs.profile.compute.aws
    if (
        config["recipe"]["method"] != "sft"
        or config["recipe"]["order_balance"] != "v1"
        or not aws
        or aws.enable_thinking is not False
        or source["kind"] != "datasets"
        or source["file"] != "train.sft.jsonl"
    ):
        raise Conflict("Order balance needs SageMaker SFT with thinking disabled")
    if not check or check.total != len(check.decisions):
        raise Conflict("Order balance requires a test split of complete release worksheets")
    folder = runs.files.sources._folder(source["kind"], source["id"])
    rows, _ = read_dataset(plain_path(folder / source["file"]), "sft", source["sha256"])
    cases = load_cases(*held_out, 1000, "exact_match")
    grades = set()
    seen = set()
    for row in rows:
        prompt = row["prompt"]
        if order_decision(prompt) != row["completion"].strip():
            raise Conflict("Check the printed rule and answer for each training worksheet")
        order = require_order(prompt)
        if order in seen:
            raise Conflict("Remove equivalent orders from the training split")
        grades.add(order.qa)
        seen.add(order)
    for case in cases:
        order = require_order(case["input"])
        if order in seen:
            raise Conflict("Use distinct orders across training and held-out worksheets")
        if order.qa not in grades:
            raise Conflict("The held-out orders include a QA grade missing from training")
        seen.add(order)
