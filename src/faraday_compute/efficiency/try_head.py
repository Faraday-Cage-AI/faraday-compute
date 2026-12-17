"""Run a bounded synthetic example with the exact checkpoint pinned by a replay.

Only the numeric table is read. Package code is never imported or extracted.
"""

import hashlib
import io
import json
import zipfile
import zlib
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from ..learning_models import Digest
from ..models import StrictModel
from .codec import LABELS, _rank_pair
from .compiled import Compiled, package
from .ledger import Candidate, Evidence

Quantity = Annotated[int, Field(strict=True, ge=0, le=10**9)]
Sku = Annotated[str, Field(pattern=r"^SKU-[0-9]{5}-[0-9]{1,4}$")]
Grade = Literal["A", "B", "C"]


class Release(StrictModel):
    task: Literal["release"]
    stock: Quantity
    reserved: Quantity
    order: Quantity
    qa: Literal["A", "B", "C", "D"]


class Available(StrictModel):
    task: Literal["available"]
    available: Quantity
    required: Quantity


class Quality(StrictModel):
    task: Literal["quality"]
    nominal_um: Quantity
    measured_um: Quantity
    tolerance_um: Quantity
    certificate: Grade


class Build(StrictModel):
    task: Literal["build"]
    review: Literal["approved", "pending"]
    failures: Quantity
    coverage_bp: Annotated[int, Field(strict=True, ge=0, le=10000)]
    minimum_bp: Annotated[int, Field(strict=True, ge=0, le=10000)]


class Support(StrictModel):
    task: Literal["support"]
    state: Literal["open", "closed", "paused"]
    now_min: Quantity
    created_min: Quantity
    sla_min: Quantity

    @model_validator(mode="after")
    def timing(self):
        if self.created_min > self.now_min:
            raise ValueError("Creation time must precede or equal the current time")
        return self


class Freight(StrictModel):
    task: Literal["freight"]
    lane: Literal["cleared", "restricted"]
    limit_kg: Quantity
    tare_kg: Quantity
    count: Quantity
    kg_each: Quantity


class Lookup(StrictModel):
    task: Literal["lookup"]
    first: Sku
    second: Sku
    stock: Annotated[dict[Sku, Quantity], Field(min_length=2, max_length=24)]

    @model_validator(mode="after")
    def check(self):
        if (
            self.first == self.second
            or self.first not in self.stock
            or self.second not in self.stock
        ):
            raise ValueError("Specify two distinct inventory keys from the table")
        return self


Example = Annotated[
    Release | Available | Quality | Build | Support | Freight | Lookup, Field(discriminator="task")
]


class Trial(StrictModel):
    archive: Digest
    example: Example


class BatchTrial(StrictModel):
    archive: Digest
    examples: list[Example] = Field(min_length=1, max_length=32)


class Head(Candidate):
    source: Literal["aws_replay", "local_candidate"] = "aws_replay"


class Item(StrictModel):
    sku: Sku
    units: Quantity


Decision = (
    Literal[
        "hold",
        "ship",
        "inspect",
        "accept",
        "promote",
        "block",
        "wait",
        "escalate",
        "split",
        "load",
    ]
    | tuple[Item, Item]
)


class Execution(Head):
    execution: Literal["operator_cpu"] = "operator_cpu"
    provider_requests: Literal[0] = 0


class Prediction(Execution):
    prediction: Decision


class BatchPrediction(Execution):
    predictions: list[Decision] = Field(min_length=1, max_length=32)


class _OperatorHead(Compiled):
    """Use already validated inventory fields without formatting and reparsing a prompt.

    Keep this outside the pinned Lambda sources so existing archives still verify.
    """

    def inventory(self, row: Release | Available) -> str:
        if isinstance(row, Release):
            tag = "R" + row.qa
            left, right = _rank_pair(row.stock - row.reserved, row.order)
        else:
            tag = "AA"
            left, right = _rank_pair(row.available, row.required)
        # The checkpoint decides even at equality or when the model is wrong.
        scores = self._table[tag + left + right]
        return LABELS[row.task][int(scores[1] > scores[0])]


def _prompt(row: Lookup | Quality | Build | Support | Freight) -> str:
    if isinstance(row, Lookup):
        return "\n".join(
            [f"Look up {row.first}, {row.second}"]
            + [f"{k} | {v} units" for k, v in row.stock.items()]
        )
    return row.model_dump_json(exclude={"task"})


def _head(evidence: Evidence, archive: str) -> Head:
    for candidate in evidence.candidates:
        if candidate.archive == archive:
            return Head(**candidate.model_dump(), source="local_candidate")
    for run in reversed(evidence.functions):
        if run.archive == archive:
            return Head(archive=archive, model=run.model, method=run.method)
    raise ValueError("Unknown model")


def available(root: Path | None, evidence: Evidence | None) -> dict[str, Head]:
    if not root or not evidence:
        return {}
    allowed = {}
    for archive in dict.fromkeys(x.archive for x in (*evidence.functions, *evidence.candidates)):
        path = root / (archive + ".zip")
        if not path.is_symlink() and path.is_file():
            allowed[archive] = _head(evidence, archive)
    return allowed


@lru_cache(maxsize=5)
def _decode(verified: bytes) -> _OperatorHead:
    with zipfile.ZipFile(io.BytesIO(verified)) as z:
        files = [x for x in z.infolist() if x.filename == "runtime/checkpoint.bin"]
        if (
            len(files) != 1
            or files[0].file_size > 256 * 1024
            or files[0].compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
        ):
            raise ValueError("Invalid table")
        with z.open(files[0]) as src:
            blob = src.read(256 * 1024 + 1)
        # Regenerate the expected runtime locally. Compression can differ across
        # zlib versions. Only bounded, byte-identical source files are accepted.
        with zipfile.ZipFile(io.BytesIO(package(blob))) as expected:
            if sorted(z.namelist()) != sorted(expected.namelist()):
                raise ValueError("Unexpected packaged files")
            for name in expected.namelist():
                if name == "runtime/checkpoint.bin":
                    continue
                content = expected.read(name)
                if z.getinfo(name).file_size != len(content):
                    raise ValueError("Incompatible runtime")
                with z.open(name) as src:
                    if src.read(len(content) + 1) != content:
                        raise ValueError("Incompatible runtime")
    return _OperatorHead(blob, hashlib.sha256(blob).hexdigest())


def _load(root: Path | None, evidence: Evidence | None, archive: str) -> tuple[Head, _OperatorHead]:
    if root is None or evidence is None:
        raise ValueError("Unknown model")
    info = _head(evidence, archive)
    path = root / (info.archive + ".zip")
    if path.is_symlink() or not path.is_file():
        raise ValueError("Unknown model")
    with path.open("rb") as f:
        raw = f.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024 or hashlib.sha256(raw).hexdigest() != info.archive:
        raise ValueError("Model changed")
    try:
        worker = _decode(raw)
    except (zipfile.BadZipFile, EOFError, RuntimeError, zlib.error, NotImplementedError) as e:
        raise ValueError("Invalid table") from e
    return info, worker


def _one(worker: _OperatorHead, row: Example):
    if isinstance(row, (Release, Available)):
        return worker.inventory(row)
    result = worker.infer(row.task, _prompt(row))
    return json.loads(result) if isinstance(row, Lookup) else result


def predict(root: Path | None, evidence: Evidence | None, trial: Trial) -> Prediction:
    info, worker = _load(root, evidence, trial.archive)
    return Prediction(**info.model_dump(), prediction=_one(worker, trial.example))


def predict_batch(
    root: Path | None, evidence: Evidence | None, trial: BatchTrial
) -> BatchPrediction:
    """Verify one archive per request and preserve order, including duplicates."""
    info, worker = _load(root, evidence, trial.archive)
    return BatchPrediction(
        **info.model_dump(), predictions=[_one(worker, row) for row in trial.examples]
    )
