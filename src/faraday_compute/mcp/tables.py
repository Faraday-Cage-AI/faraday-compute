"""Small, local synthetic classification experiment for structured decisions."""

from collections import Counter
from itertools import product
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from ..learning_models import Contract, Name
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


def features(spec):
    # Keep original dimensions and enumerate each signed combination only once up to sign.
    indices = [spec.columns.index(key) for key in spec.quantities]
    terms = [[(i, 1)] for i in range(len(spec.columns))]
    for signs in product((0, 1, -1), repeat=len(indices)):
        terms1 = [(i, s) for i, s in zip(indices, signs, strict=True) if s]
        if len(terms1) > 1 and terms1[0][1] == 1:
            terms.append(terms1)
    return terms


def impurity(size, positive):
    return 2 * positive * (size - positive) / size


def fit(data, labels, depth=0):
    # Greedy Gini gain. Every internal node has at least three observations on each side.
    n = len(labels)
    positives = sum(labels)
    best = None
    threshold = impurity(n, positives)
    if depth < 5 and threshold > 0 and n >= 6:
        for j, column in enumerate(zip(*data, strict=True)):
            ordered = sorted(zip(column, labels, strict=True))
            left = 0
            for i in range(1, n):
                value, label = ordered[i - 1]
                left += label
                right = ordered[i][0]
                if i < 3 or n - i < 3 or value == right:
                    continue
                loss = impurity(i, left) + impurity(n - i, positives - left)
                if loss < threshold:
                    best = (j, (value + right) / 2)
                    threshold = loss
    if best is None:
        return {"prediction": int(positives * 2 > n), "n": n, "positive": positives}
    j, cut = best

    def branch(side):
        ids = [i for i, x in enumerate(data) if (x[j] <= cut) == side]
        return fit([data[i] for i in ids], [labels[i] for i in ids], depth + 1)

    return {"feature": j, "cut": cut, "le": branch(True), "gt": branch(False)}


def transform(row, terms):
    return [sum(row[i] * sign for i, sign in term) for term in terms]


def predict(row, tree):
    node = tree
    while "prediction" not in node:
        node = node["le"] if row[node["feature"]] <= node["cut"] else node["gt"]
    return node["prediction"]


async def train_table_model(op, args):
    """Train an experimental binary decision tree locally on approved synthetic integer rows.
    No external compute or Studio artifact. Encode categories as indicator columns. Ties predict 0.
    """
    if not args.approved:
        raise Problem("Confirm local fitting on synthetic rows.")
    terms = features(args)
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
    outputs = [predict(transform(r, model["terms"]), model["tree"]) for r in args.rows]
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
