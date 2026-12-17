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

from ..learning_models import Digest, Name
from ..models import StrictModel
from .compiled import Compiled, package
from .ledger import Evidence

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


class Head(StrictModel):
    archive: Digest
    model: Name
    method: Literal["direct", "ensemble", "expanded"]


class Item(StrictModel):
    sku: Sku
    units: Quantity


class Prediction(Head):
    execution: Literal["operator_cpu"] = "operator_cpu"
    provider_requests: Literal[0] = 0
    prediction: (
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


def _prompt(row: Example) -> str:
    if isinstance(row, Release):
        return f"Stock {row.stock} | Reserved {row.reserved} | QA {row.qa} | Order {row.order}"
    if isinstance(row, Available):
        return f"Available = {row.available}, Required = {row.required}"
    if isinstance(row, Lookup):
        return "\n".join(
            [f"Look up {row.first}, {row.second}"]
            + [f"{k} | {v} units" for k, v in row.stock.items()]
        )
    return row.model_dump_json(exclude={"task"})


def available(root: Path | None, evidence: Evidence | None) -> dict[str, Head]:
    if not root or not evidence:
        return {}
    allowed = {}
    for run in evidence.functions:
        path = root / (run.archive + ".zip")
        if not path.is_symlink() and path.is_file():
            allowed[run.archive] = Head(archive=run.archive, model=run.model, method=run.method)
    return allowed


@lru_cache(maxsize=5)
def _decode(verified: bytes) -> Compiled:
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
    return Compiled(blob, hashlib.sha256(blob).hexdigest())


def predict(root: Path | None, evidence: Evidence | None, trial: Trial) -> Prediction:
    info = available(root, evidence).get(trial.archive)
    if info is None or root is None:
        raise ValueError("Unknown model")
    path = root / (info.archive + ".zip")
    with path.open("rb") as f:
        raw = f.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024 or hashlib.sha256(raw).hexdigest() != info.archive:
        raise ValueError("Model changed")
    try:
        worker = _decode(raw)
    except (zipfile.BadZipFile, EOFError, RuntimeError, zlib.error, NotImplementedError) as e:
        raise ValueError("Invalid table") from e
    row = trial.example
    result = worker.infer(row.task, _prompt(row))
    return Prediction(
        **info.model_dump(), prediction=json.loads(result) if isinstance(row, Lookup) else result
    )
