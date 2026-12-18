"""Bounded numeric observations from the optimizer; never a release or billing gate."""

import math
import os
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from .connectors import strict_json
from .model_snapshot import plain_path
from .models import StrictModel, TrainingMethod
from .source_data import encode, sha
from .training_artifact import TrainingBinding

FILENAME = "training-metrics.json"
MAX_BYTES = 256 * 1024
MAX_POINTS = 200
MetricName = Literal[
    "loss",
    "learning_rate",
    "grad_norm",
    "reward",
    "reward_std",
    "frac_reward_zero_std",
    "entropy",
    "kl",
    "rewards/chosen",
    "rewards/rejected",
    "rewards/accuracies",
    "rewards/margins",
]
NAMES = set(MetricName.__args__)
Number = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=-1e100, le=1e100)]


class MetricPoint(StrictModel):
    step: int = Field(strict=True, ge=1, le=10000)
    elapsed_seconds: float = Field(strict=True, ge=0, allow_inf_nan=False)
    values: dict[MetricName, Number] = Field(min_length=1, max_length=len(NAMES))


class MetricsSnapshot(StrictModel):
    schema_version: Literal[1] = 1
    binding: TrainingBinding | None
    method: TrainingMethod
    max_steps: int = Field(strict=True, ge=1, le=10000)
    logging_steps: int = Field(strict=True, ge=1, le=50)
    sequence: int = Field(strict=True, ge=1, le=10010)
    started_at: AwareDatetime
    observed_at: AwareDatetime
    elapsed_seconds: float = Field(strict=True, ge=0, allow_inf_nan=False)
    steps: int = Field(strict=True, ge=0, le=10000)
    optimizer_finished: bool = Field(strict=True)
    omitted_values: int = Field(strict=True, ge=0, le=1000000)
    points: list[MetricPoint] = Field(max_length=MAX_POINTS)

    @model_validator(mode="after")
    def consistent(self):
        if self.steps > self.max_steps or self.logging_steps != math.ceil(
            self.max_steps / MAX_POINTS
        ):
            raise ValueError("Metrics do not match the training step limit")
        if self.binding and (
            self.binding.method != self.method or self.binding.max_steps != self.max_steps
        ):
            raise ValueError("Metrics do not match their training binding")
        previous_step, previous_elapsed = 0, 0
        for point in self.points:
            if (
                not previous_step < point.step <= self.steps
                or not previous_elapsed <= point.elapsed_seconds <= self.elapsed_seconds
            ):
                raise ValueError("Training observations are not ordered")
            previous_step, previous_elapsed = point.step, point.elapsed_seconds
        return self


class MetricsWriter:
    """Write at most 200 logging intervals and two lifecycle observations, atomically."""

    def __init__(self, output, config, binding=None):
        self.output = plain_path(Path(output))
        self.clock = time.monotonic()
        self.disabled = False
        at = datetime.now(UTC).isoformat()
        self.data = dict(
            schema_version=1,
            binding=binding.model_dump(mode="json") if binding else None,
            method=config["method"],
            max_steps=config["max_steps"],
            logging_steps=math.ceil(config["max_steps"] / MAX_POINTS),
            sequence=0,
            started_at=at,
            observed_at=at,
            elapsed_seconds=0.0,
            steps=0,
            optimizer_finished=False,
            omitted_values=0,
            points=[],
        )

    def record(self, step, logs=None, *, finished=False):
        if self.disabled:
            return
        if type(step) is not int or not self.data["steps"] <= step <= self.data["max_steps"]:
            raise ValueError("Optimizer step is outside the configured run")
        elapsed = max(self.data["elapsed_seconds"], time.monotonic() - self.clock)
        values = {}
        for key, value in (logs or {}).items():
            if key not in NAMES:
                continue
            if type(value) in {int, float} and math.isfinite(value) and abs(value) <= 1e100:
                values[key] = float(value)
            else:
                self.data["omitted_values"] += 1
        if values and step > (self.data["points"][-1]["step"] if self.data["points"] else 0):
            if len(self.data["points"]) >= MAX_POINTS:
                raise ValueError("Training logging interval exceeded its bounded history")
            self.data["points"].append(dict(step=step, elapsed_seconds=elapsed, values=values))
        self.data.update(
            steps=step,
            observed_at=datetime.now(UTC).isoformat(),
            elapsed_seconds=elapsed,
            sequence=self.data["sequence"] + 1,
            optimizer_finished=finished or self.data["optimizer_finished"],
        )
        content = encode(MetricsSnapshot.model_validate(self.data).model_dump(mode="json"))
        if len(content) > MAX_BYTES:
            raise ValueError("Training metrics exceed their storage limit")
        temporary = None
        try:
            self.output.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".metrics-", dir=self.output)
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.output / FILENAME)
            directory = os.open(self.output, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            # Telemetry failure does not alter optimization or authorize a retry.
            self.disabled = True
        finally:
            if temporary is not None:
                try:
                    Path(temporary).unlink(missing_ok=True)
                except OSError:
                    pass


def trainer_callback(writer):
    # Keep optional training dependencies out of the operator process.
    from transformers import TrainerCallback

    class CaptureMetrics(TrainerCallback):
        def on_train_begin(self, args, state, control, **kwargs):
            if state.is_world_process_zero:
                writer.record(state.global_step)

        def on_log(self, args, state, control, logs=None, **kwargs):
            if (
                state.is_world_process_zero
                and state.global_step
                and any(k in NAMES for k in (logs or {}))
            ):
                writer.record(state.global_step, logs)

        def on_train_end(self, args, state, control, **kwargs):
            if state.is_world_process_zero:
                writer.record(state.global_step, finished=True)

    return CaptureMetrics()


def collect_metrics(folder, binding, previous=None):
    """Retain verified numeric history when the worker file is missing or damaged."""
    from .managed_files import read_file

    previous = previous or {}
    saved = previous.get("snapshot")
    try:
        raw = read_file(folder / FILENAME, MAX_BYTES)
        snapshot = MetricsSnapshot.model_validate(strict_json(raw.decode())).model_dump(mode="json")
        if snapshot["binding"] != binding:
            raise ValueError("Metrics belong to a different training contract")
        if saved and (
            snapshot["sequence"] < saved["sequence"]
            or snapshot["steps"] < saved["steps"]
            or snapshot["elapsed_seconds"] < saved["elapsed_seconds"]
            or snapshot["omitted_values"] < saved["omitted_values"]
            or snapshot["started_at"] != saved["started_at"]
            or snapshot["points"][: len(saved["points"])] != saved["points"]
            or (saved["optimizer_finished"] and not snapshot["optimizer_finished"])
            or (snapshot["sequence"] == saved["sequence"] and snapshot != saved)
        ):
            raise ValueError("Recorded training history changed")
        return {"state": "reported", "snapshot": snapshot}
    except FileNotFoundError:
        if not saved:
            return previous or None
    except (ValueError, OSError, RecursionError):
        pass
    return {"state": "unavailable", **({"snapshot": saved} if saved else {})}


def metrics_summary(record):
    snapshot = record.get("snapshot") or {}
    points = snapshot.get("points", [])
    return {
        "state": record["state"],
        "digest": sha(encode(record)),
        "steps": snapshot.get("steps"),
        "updated_at": snapshot.get("observed_at"),
        "points": len(points),
        "latest": points[-1]["values"] if points else {},
        "omitted_values": snapshot.get("omitted_values", 0),
    }
