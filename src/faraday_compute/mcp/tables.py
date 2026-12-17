"""Small, local synthetic classification experiment for structured decisions."""

from collections import Counter
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from ..learning_models import Contract, Name
from ..table_tree import features, fit, predict, transform
from .operator import Problem

Integer = Annotated[int, Field(strict=True, ge=-(10**12), le=10**12)]
Row = Annotated[list[Integer], Field(min_length=1, max_length=16)]
Rows = Annotated[list[Row], Field(min_length=1, max_length=1000)]
Label = Annotated[int, Field(ge=0, le=1, strict=True)]


def check_rows(rows, width):
    if any(len(row) != width for row in rows):
        raise ValueError("Match the training columns")


class Table(Contract):
    evidence_kind: Literal["synthetic"]
    columns: list[Name] = Field(min_length=1, max_length=16)
    quantities: list[Name] = Field(
        default_factory=list,
        max_length=4,
        description="Generate sums and differences of up to four comparable numeric columns.",
    )
    rows: Rows
    labels: list[Label] = Field(min_length=6, max_length=1000)
    approved: StrictBool

    @model_validator(mode="after")
    def training_set(self):
        if (
            len(set(self.columns)) != len(self.columns)
            or len(set(self.quantities)) != len(self.quantities)
            or not set(self.quantities).issubset(self.columns)
        ):
            raise ValueError("Use distinct column names and a subset for quantities")
        check_rows(self.rows, len(self.columns))
        if (
            len(self.labels) != len(self.rows)
            or len(set(map(tuple, self.rows))) != len(self.rows)
            or min(self.labels.count(i) for i in (0, 1)) < 3
        ):
            raise ValueError("Use distinct rows and at least three examples of each class")
        return self


class Predict(Contract):
    model_id: UUID
    rows: Rows
    expected: list[Label] | None = Field(
        None,
        min_length=1,
        max_length=1000,
        description="Optional held-out labels, used only for scoring.",
    )


async def train_table_model(op, args):
    """Train an experimental binary decision tree locally on approved synthetic integer rows.
    No external compute or Studio artifact. Encode categories as indicator columns. Ties predict 0.
    """
    if not args.approved:
        raise Problem("Confirm local fitting on synthetic rows.")
    terms = features(args.columns, args.quantities)
    start = perf_counter()
    tree = fit([transform(row, terms) for row in args.rows], args.labels)
    elapsed = perf_counter() - start
    key = op.remember(
        "table",
        {
            "terms": terms,
            "tree": tree,
            "rows": set(map(tuple, args.rows)),
            "width": len(args.columns),
        },
    )
    return {
        "model_id": key,
        "execution": "local_cpu",
        "evidence_kind": "synthetic",
        "training_rows": len(args.rows),
        "training_seconds": elapsed,
        "provider_requests": 0,
        "columns": args.columns,
        "features": [
            [{"column": args.columns[i], "multiplier": s} for i, s in term] for term in terms
        ],
        "tree": tree,
        "saved_in_studio": False,
    }


async def predict_table(op, args):
    """Predict on synthetic integer rows using an in-memory tree. Optional labels score fresh rows.
    Timing covers local feature calculation and prediction only, excluding MCP and networking.
    """
    model = op.review("table", args.model_id)
    check_rows(args.rows, model["width"])
    if args.expected is not None:
        keys = set(map(tuple, args.rows))
        if (
            len(keys) != len(args.rows)
            or len(args.expected) != len(args.rows)
            or keys.intersection(model["rows"])
        ):
            raise Problem("Score distinct unseen rows with one label per row.")
    start = perf_counter()
    outputs = [predict(r, model["terms"], model["tree"]) for r in args.rows]
    result = {
        "execution": "local_cpu",
        "provider_requests": 0,
        "evidence_kind": "synthetic",
        "predictions": outputs,
        "inference_seconds": perf_counter() - start,
    }
    if args.expected is not None:
        counts = Counter(zip(args.expected, outputs, strict=True))
        result["evaluation"] = {
            "correct": counts[(0, 0)] + counts[(1, 1)],
            "total": len(outputs),
            "false_positive": counts[(0, 1)],
            "false_negative": counts[(1, 0)],
        }
    return result
