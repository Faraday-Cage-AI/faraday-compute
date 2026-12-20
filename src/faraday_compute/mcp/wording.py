"""Hold out new comparison inputs and sentence patterns for the final test."""

from collections import Counter
from random import Random
from typing import Literal

from pydantic import Field, model_validator

from ..learning_models import Contract
from ..reviewed_uploads import Example, partition_rows
from ..source_data import SourceStore, encode, sha
from ..synthetic_examples import SyntheticExamples
from .operator import Problem


class WordingTest(Contract):
    count: int = Field(strict=True, ge=24, le=984, multiple_of=24)
    style: Literal["fields", "stock_request"] = "fields"


class SyntheticPreview(SyntheticExamples):
    wording_test: WordingTest | None = Field(
        default=None,
        description="Extra comparison tests. Use a multiple of 24, up to 1,000 total rows.",
    )

    @model_validator(mode="after")
    def check_wording(self):
        if not self.wording_test:
            return self
        if self.task != "compare" or self.input_format != "worksheet" or self.offset:
            raise ValueError("Use a single worksheet comparison for a wording test")
        if self.count + self.wording_test.count > 1000:
            raise ValueError("At most 1,000 rows including the wording test")
        if self.wording_test.style == "stock_request" and (
            self.left,
            self.right,
            self.yes,
            self.no,
        ) != ("Stock", "Demand", "yes", "no"):
            raise ValueError("Stock requests require Stock, Demand, yes and no")
        return self


def _sentences(spec):
    if spec.wording_test.style == "stock_request":
        return (
            "Stockroom check. We have {a} available and need {b}. "
            "Can we fulfill the request in full? Answer yes or no only.",
            "A request came in for {b} units. The bin contains {a} units. "
            "Is there enough in the bin? Answer yes or no only.",
            "Available units: {a}. Required units: {b}. "
            "Can the entire request be covered? Reply with only yes or no.",
            "Is it possible to fill a {b}-piece request from {a} pieces in stock? "
            "Reply with yes or no only.",
        )
    left, right = spec.left, spec.right
    choices = f"Reply only {spec.yes} if true or {spec.no} if false."
    return (
        f"{left} is {{a}} and {right} is {{b}}. Is {left} at least {right}? {choices}",
        f"{right} is {{b}}. {left} is {{a}}. Is {right} less than or equal to {left}? {choices}",
        f"Check whether {left} ({{a}}) equals or exceeds {right} ({{b}}). {choices}",
        f"Given {right} = {{b}} and {left} = {{a}}, is {left} no smaller than {right}? {choices}",
    )


def _counts(rows, split):
    return Counter(SourceStore._split(r.group, split) for r in rows)


def add_wording_test(spec, rows, preview):
    """Reserve one test group before sampling, then check the actual upload partition."""
    seed = spec.seed + 1
    split = partition_rows("preview", rows)
    counts = _counts(rows, split)
    used = {row.group for row in rows}
    # Tiny sets may have found their first nonempty partition on a later seed.
    # An extra group can make an earlier seed viable. Check the group alone
    # before sampling any values, and preserve the exact original seed.
    for attempt in range(64):
        group = sha(encode(["reserved-test", seed, attempt]))
        if group not in used and SourceStore._split(group, split) == "test":
            probe = rows[0].model_copy(update={"group": group})
            if partition_rows("preview", [*rows, probe]).split_seed == split.split_seed:
                break
    else:
        # Keeping the original group set guarantees the same assignment.
        group = next(r.group for r in rows if SourceStore._split(r.group, split) == "test")
    shared = group in used

    rng = Random(seed)
    prompts = _sentences(spec)
    samples = []
    for i in range(spec.wording_test.count):
        # Each sentence sees three positive and three negative answers per block.
        # Check the original generator's group identity to exclude repeated operands.
        for _ in range(256):
            b = rng.randint(150, 9999)
            a = b + (0, 1, -1, -rng.randint(2, 120), rng.randint(2, 120), -1)[(i // 4) % 6]
            key = sha(encode([spec.left, a, spec.right, b]))
            if key not in used:
                used.add(key)
                break
        else:
            raise Problem("Unable to find unique comparison inputs. Choose another seed.")
        samples.append((prompts[i % 4].format(a=a, b=b), a - b))
    rng.shuffle(samples)
    for prompt, delta in samples:
        answer, other = (spec.yes, spec.no) if delta >= 0 else (spec.no, spec.yes)
        rows.append(
            Example(
                row=len(rows) + 1,
                group=group,
                prompt=prompt,
                answer=answer,
                rejected=other if spec.pairs else None,
            )
        )

    combined = partition_rows("preview", rows)
    if combined.split_seed != split.split_seed:
        raise Problem("The extra cases would change the split. Increase the original count.")
    preview.update(
        version="numeric-wording-v1",
        recipe=spec.model_dump(),
        edge_cases=preview["edge_cases"] + sum(abs(d) <= 1 for _, d in samples),
        labels=dict(Counter(r.answer for r in rows)),
        wording_test={
            "seed": seed,
            "count": len(samples),
            "shares_test_group": shared,
            "first_test_row": counts["test"] + 1,
            "last_test_row": counts["test"] + len(samples),
            "counts": dict(_counts(rows, combined)),
        },
    )
