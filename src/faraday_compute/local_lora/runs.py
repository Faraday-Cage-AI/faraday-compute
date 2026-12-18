"""One local GPU job per home operator. The managed controller owns the installation lock."""

import fcntl
import os
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StrictBool

from ..compute_policy import require_local_compute
from ..learning_models import Contract, Digest
from ..managed_files import read_file, write_once
from ..model_snapshot import plain_path
from ..source_data import encode
from ..store import Conflict
from . import reviewed
from .choices import Models, Pair, Saved, Select
from .issues import LocalWorkerConflict
from .recipe import (
    LIMIT_SECONDS,
    PIN,
    RECIPE,
    Progress,
    Report,
    compare,
    digest,
    examples,
    snapshot,
)

MAX_ADAPTER = 8 * 1024 * 1024


class StartLocal(Contract):
    run_id: UUID
    previous_id: UUID | None
    recipe_sha256: Digest
    approved: StrictBool


class PreviewNames(Contract):
    order_balance: StrictBool = False
    label_names: reviewed.LabelNames | None = None
    examples: reviewed.TrainingExamples | None = None


class StartDataset(StartLocal):
    order_balance: StrictBool = False
    compare_to: Digest | None = None
    replace_id: UUID | None = None
    examples: reviewed.TrainingExamples | None = None
    label_names: reviewed.LabelNames | None = None


class Attempt(Contract):
    run_id: UUID
    started_at: datetime
    status: Literal["running", "stopped", "failed", "completed", "interrupted", "timed_out"]
    seconds: float = Field(default=0, ge=0, allow_inf_nan=False)


class History(Contract):
    # Store names in original label order. Keep prompts and expected answers in the dataset.
    running_balance: StrictBool = False
    result_balance: StrictBool = False
    running_extra: reviewed.AddedRows | None = None
    result_extra: reviewed.AddedRows | None = None
    running_names: reviewed.StoredNames | None = None
    result_names: reviewed.StoredNames | None = None
    pair: Pair | None = None
    previous: reviewed.PreviousTrial | None = None
    attempt: Attempt | None = None
    result_id: UUID | None = None


@contextmanager
def gpu_lease(root):
    # The worker inherits this open description. Closing the parent's copy must not
    # unlock it while a worker is importing MLX or outliving an operator crash.
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root / "gpu.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LocalWorkerConflict("busy") from None
        yield fd
    finally:
        os.close(fd)


def start_worker(
    python: Path, directory: Path, lease: int, *, payload=None, pin=PIN, prediction_fd=None
):
    require_local_compute()
    # No credentials, model paths, customer text or request JSON in the environment.
    return subprocess.Popen(
        [str(python), "-I", "-m", "faraday_compute.local_lora.worker"],
        cwd=directory,
        pass_fds=tuple(fd for fd in (lease, payload, prediction_fd) if fd is not None),
        env={
            "LOCAL_LORA_LEASE": str(lease),
            "HOME": str(Path.home()),
            "LOCAL_LORA_RECIPE": pin,
            **({"LOCAL_LORA_OUTPUT_FD": str(prediction_fd)} if prediction_fd is not None else {}),
            **({"LOCAL_LORA_BATCH_FD": str(payload)} if payload is not None else {}),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "AWS_EC2_METADATA_DISABLED": "true",
            "DO_NOT_TRACK": "1",
            "TOKENIZERS_PARALLELISM": "false",
            "OMP_NUM_THREADS": "2",
        },
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        umask=0o077,
    )


def stop_worker(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class LocalRuns:
    def __init__(self, settings, controller, *, source=None, dataset=None):
        self.python = settings.local_lora_python
        self.controller = controller
        self.root = plain_path(
            settings.data_dir.resolve() / "local-lora" / digest(settings.tenant.encode())
        )
        self.gpu_root = self.root
        self.source = source
        self.dataset = dataset
        if dataset is not None:
            self.root = plain_path(self.root / "datasets" / dataset)
        self.record = self.root / "history.json"
        self.lock = threading.RLock()
        self.process = None
        self.thread = None
        self.closed = False

    def _plan(self, stored_names=None, extra=None):
        if self.dataset is not None:
            self._check_names(stored_names)
            self._check_extra(extra)
            return reviewed.prepare(
                self.source, self.controller.runs.profile, self.dataset
            ).restore(stored_names, extra)
        return None

    def _check_balance(self, enabled):
        if enabled and (self.dataset is None or self.controller.runs.profile is not None):
            raise Conflict("Order balance requires a standalone local workspace.")

    def _check_extra(self, examples):
        if examples is not None and (
            self.dataset is None or self.controller.runs.profile is not None
        ):
            raise Conflict("Additional examples require a standalone local workspace.")

    def _check_names(self, names):
        if names is not None and (self.dataset is None or self.controller.runs.profile is not None):
            raise Conflict("Custom label names require a standalone local workspace.")

    def _history(self):
        try:
            history = History.model_validate_json(read_file(self.record, 65536))
        except FileNotFoundError:
            return History()
        if history.pair:
            if (
                self.dataset is None
                or self.controller.runs.profile is not None
                or not history.previous
                or not history.result_id
            ):
                raise ValueError("Missing standalone model history")
            if (
                history.attempt
                and history.attempt.status in ("running", "interrupted")
                and (history.attempt.run_id in (history.previous.run_id, history.result_id))
            ):
                raise ValueError("Invalid training attempt")
        self._check_balance(history.result_balance or history.running_balance)
        self._check_extra(history.result_extra)
        self._check_extra(history.running_extra)
        self._check_names(history.result_names)
        self._check_names(history.running_names)
        if history.attempt and history.attempt.status == "running" and self.process is None:
            # No PID-based adoption or automatic retry after an operator restart.
            history.attempt.status = "interrupted"
        return history

    def _discard_interrupted(self, history):
        previous = history.attempt
        if previous and previous.status == "interrupted" and previous.run_id != history.result_id:
            path = plain_path(self.root / previous.run_id.hex)
            if path.exists():
                shutil.rmtree(path)

    def recover(self):
        # A worker may still own the lease. Admission checks again before replacing
        # the old receipt, even if it had to defer cleanup at startup.
        with self.lock:
            try:
                history = self._history()
                if history.attempt and history.attempt.status == "interrupted":
                    with gpu_lease(self.gpu_root):
                        self._discard_interrupted(history)
            except (OSError, ValueError):
                # A busy lease or damaged optional lab must not block other workspace
                # services. Reads and new admissions still verify the receipt.
                return

    def _save(self, history):
        tmp = self.root / (uuid4().hex + ".tmp")
        write_once(tmp, history.model_dump_json().encode())
        tmp.replace(self.record)

    def _verified(self, identifier, plan):
        folder = self.root / identifier.hex
        cls = reviewed.ReviewedReport if plan else Report
        report = cls.model_validate_json(read_file(folder / "report.json", 65536))
        pin = digest(encode(plan.recipe())) if plan else PIN
        data = read_file(folder / "adapter.safetensors", MAX_ADAPTER)
        if report.recipe_sha256 != pin or not data or digest(data) != report.adapter_sha256:
            raise ValueError("Adapter mismatch")
        return (plan.compare(report) if plan else compare(report)), data

    def _models(self, history, source):
        if not history.result_id:
            return None
        plan = (
            source.restore(history.result_names, history.result_extra, history.result_balance)
            if source
            else None
        )
        latest = Saved(history.result_id, plan, *self._verified(history.result_id, plan))
        earlier = None
        if pair := history.pair:
            identifier = history.previous.run_id
            prior = source.restore(pair.names, pair.extra, pair.order_balance)
            earlier = Saved(identifier, prior, *self._verified(identifier, prior))
            if earlier.reference() != history.previous:
                raise ValueError("Earlier decisions changed")
        return Models(latest, earlier, history.pair)

    def select(self, identifier, body: Select):
        with self.lock, gpu_lease(self.gpu_root):
            history = self._history()
            if self.process or not history.pair or not self.controller.accepting():
                raise Conflict("Wait for training and open the comparison before switching.")
            models = self._models(history, self._plan())
            models.select(identifier, body)
            self._save(history)
            return self.status()

    def _ready(self):
        return bool(
            not self.closed
            and self.controller.accepting()
            and self.python.is_absolute()
            and self.python.is_file()
            and os.access(self.python, os.X_OK)
            and all(
                (snapshot() / name).is_file()
                for name in (
                    "config.json",
                    "tokenizer.json",
                    "model.safetensors.index.json",
                    *(f"model-{i:05}-of-00003.safetensors" for i in (1, 2, 3)),
                )
            )
        )

    def status(self, preview: PreviewNames | None = None):
        with self.lock:
            source = self._plan()
            history = self._history()
            current = history.attempt
            saved = (
                source.restore(history.result_names, history.result_extra, history.result_balance)
                if source
                else None
            )
            plan = saved
            if preview is not None:
                self._check_names(preview.label_names)
                self._check_extra(preview.examples)
                self._check_balance(preview.order_balance)
                plan = (
                    source.with_balance(preview.order_balance)
                    .with_examples(preview.examples)
                    .with_names(preview.label_names)
                )
            elif source and current and current.status == "running":
                plan = source.restore(
                    history.running_names, history.running_extra, history.running_balance
                )
            recipe = plan.recipe() if plan else RECIPE
            progress = None
            if current and current.status == "running":
                current.seconds = round(time.monotonic() - self.started, 1)
                try:
                    progress = Progress.model_validate_json(
                        read_file(self.root / current.run_id.hex / "progress.json", 1024)
                    )
                except (FileNotFoundError, ValueError):
                    progress = Progress(phase="loading", completed=0)
            result = None
            selection = {}
            if source and source.can_calculate_balance and self.controller.runs.profile is None:
                selection["can_calculate_balance"] = True
                selection["result_balance"] = history.result_balance
                selection["earlier_balance"] = bool(history.pair and history.pair.order_balance)
            if models := self._models(history, source):
                if source and self.controller.runs.profile is None:
                    selection["review"] = models.review().model_dump(mode="json")
                    if models.earlier and models.earlier.plan.label_names:
                        selection["earlier_names"] = [
                            name.model_dump() for name in models.earlier.plan.label_names
                        ]
                result = models.latest.result
                if saved and history.previous:
                    history.previous.attach(saved, result)
                if saved and (unseen := saved.review_qa(saved.batch.prompts)):
                    result["review_qa"] = unseen
            return {
                **selection,
                "ready": self._ready(),
                "recipe": recipe,
                "sample": source.batch.training[:2] if source else examples()[-2:],
                **(
                    {"label_names": [p.model_dump() for p in plan.label_names]}
                    if plan and plan.label_names
                    else {}
                ),
                **(
                    {
                        "coverage": plan.coverage(),
                        "can_predict": self.controller.runs.profile is None,
                    }
                    if plan
                    else {}
                ),
                "recipe_sha256": digest(encode(recipe)),
                **history.model_dump(
                    mode="json",
                    exclude={
                        "running_balance",
                        "result_balance",
                        "running_names",
                        "result_names",
                        "previous",
                        "pair",
                        "running_extra",
                        "result_extra",
                    },
                ),
                "progress": progress.model_dump() if progress else None,
                "result": result,
            }

    def start(self, body):
        require_local_compute()
        with self.lock:
            history = self._history()
            last = history.attempt.run_id if history.attempt else None
            source = self._plan()
            names = body.label_names if isinstance(body, StartDataset) else None
            self._check_names(names)
            extra = body.examples if isinstance(body, StartDataset) else None
            self._check_extra(extra)
            balance = body.order_balance if isinstance(body, StartDataset) else False
            self._check_balance(balance)
            plan = (
                source.with_balance(balance).with_examples(extra).with_names(names)
                if source
                else None
            )
            pin = digest(encode(plan.recipe())) if plan else PIN
            if not body.approved or body.recipe_sha256 != pin:
                raise Conflict("Review this local recipe before training.")
            if self.process or last != body.previous_id or body.run_id in {last, history.result_id}:
                raise Conflict("Training changed. Refresh to check the latest run.")
            if not self._ready():
                raise Conflict("Check the local MLX environment and cached Qwen3-4B weights.")
            if not plan:
                examples()
                examples(audit=True)
            # Verify the previous export before launching so a corrupt receipt cannot
            # hide a successful dispatch behind an error response.
            models = self._models(history, source)
            compare_to = body.compare_to if isinstance(body, StartDataset) else None
            replace_id = body.replace_id if isinstance(body, StartDataset) else None
            if compare_to is not None or replace_id is not None or history.pair:
                if not models or not source or self.controller.runs.profile is not None:
                    raise Conflict("Choose a completed standalone model to compare.")
                models.check_start(compare_to, replace_id)
                if models.earlier and body.run_id == models.earlier.identifier:
                    raise Conflict("Choose a new run ID.")
            with gpu_lease(self.gpu_root) as lease:
                self._discard_interrupted(history)
                folder = self.root / body.run_id.hex
                folder.mkdir(mode=0o700, parents=True)
                self.started = time.monotonic()
                history.running_balance = balance
                history.running_extra = plan.batch.additions if plan else None
                history.running_names = plan.stored_names if plan else None
                history.attempt = Attempt(
                    run_id=body.run_id, started_at=datetime.now(UTC), status="running"
                )
                self._save(history)
                try:
                    if plan:
                        # Anonymous file, inherited by descriptor. Nothing to clean up on crash.
                        with tempfile.TemporaryFile(dir=folder) as payload:
                            payload.write(
                                plan.batch.model_dump_json(exclude_defaults=True).encode()
                            )
                            payload.seek(0)
                            self.process = start_worker(
                                self.python, folder, lease, payload=payload.fileno(), pin=pin
                            )
                    else:
                        self.process = start_worker(self.python, folder, lease)
                    self.thread = threading.Thread(
                        target=self._watch, args=(self.process, history, compare_to), daemon=True
                    )
                    self.thread.start()
                except (OSError, RuntimeError):
                    if self.process:
                        stop_worker(self.process)
                    self.process = self.thread = None
                    history.attempt.status = "failed"
                    history.running_balance = False
                    history.running_extra = None
                    history.running_names = None
                    self._save(history)
                    shutil.rmtree(folder, ignore_errors=True)
                    raise Conflict(
                        "The local worker could not start. Check the MLX installation."
                    ) from None
            return self.status()

    def _watch(self, process, history, compare_to):
        attempt = history.attempt
        previous = history.result_id
        final = "failed"
        reference = pair = None
        discard_on_success = previous
        try:
            code = process.wait(timeout=LIMIT_SECONDS)
            if code == 0:
                source = self._plan()
                plan = (
                    source.restore(
                        history.running_names, history.running_extra, history.running_balance
                    )
                    if source
                    else None
                )
                report, data = self._verified(attempt.run_id, plan)
                if previous and source:
                    models = self._models(history, source)
                    reference = models.active.reference()
                    if compare_to is not None:
                        if models.review().sha256 != compare_to:
                            raise ValueError("Comparison changed during training")
                        pair = models.keep(Saved(attempt.run_id, plan, report, data))
                        discard_on_success = models.other.identifier if models.other else None
                final = "completed"
        except subprocess.TimeoutExpired:
            stop_worker(process)
            final = "timed_out"
        except (ValueError, OSError, Conflict):
            pass
        finally:
            with self.lock:
                if self.process is process:
                    self.process = None
                    attempt.status = final
                    attempt.seconds = round(time.monotonic() - self.started, 1)
                    if final == "completed":
                        history.pair = pair
                        history.previous = reference
                        history.result_id = attempt.run_id
                        history.result_names = history.running_names
                        history.result_balance = history.running_balance
                        history.result_extra = history.running_extra
                    history.running_balance = False
                    history.running_extra = None
                    history.running_names = None
                    self._save(history)
                    discard = discard_on_success if final == "completed" else attempt.run_id
                    if discard:
                        shutil.rmtree(self.root / discard.hex, ignore_errors=True)

    def stop(self, identifier):
        with self.lock:
            history = self._history()
            current = history.attempt
            if not current or current.run_id != identifier or not self.process:
                raise Conflict("This run has already ended. Refresh for the result.")
            stop_worker(self.process)
            self.process = None
            current.status = "stopped"
            history.running_names = None
            history.running_balance = False
            history.running_extra = None
            current.seconds = round(time.monotonic() - self.started, 1)
            self._save(history)
            shutil.rmtree(self.root / identifier.hex, ignore_errors=True)
            return self.status()

    def close(self):
        with self.lock:
            self.closed = True
            if self.process:
                self.stop(self._history().attempt.run_id)
        if self.thread:
            self.thread.join(timeout=5)

    def adapter(self, identifier):
        with self.lock:
            history = self._history()
            if identifier not in (
                history.result_id,
                history.previous.run_id if history.pair else None,
            ):
                raise HTTPException(404, "No verified adapter for this run.")
            return self._models(history, self._plan()).find(identifier).data


def call(fn, *args):
    try:
        return fn(*args)
    except Conflict:
        raise
    except (ValueError, OSError, KeyError, TypeError):
        raise HTTPException(
            503, "Could not verify the local files. Check this installation."
        ) from None


def adapter_file(data, identifier):
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="qwen3-{identifier}.safetensors"',
            "Cache-Control": "no-store",
        },
    )


def local_router(lab):
    router = APIRouter(prefix="/v1/local-lora", tags=["Local training"])

    @router.get("")
    def status():
        return call(lab.status)

    @router.post("", status_code=202)
    def start(body: StartLocal):
        return call(lab.start, body)

    @router.post("/{identifier}/stop")
    def stop(identifier: UUID):
        return call(lab.stop, identifier)

    @router.get("/{identifier}/adapter")
    def download(identifier: UUID):
        return adapter_file(call(lab.adapter, identifier), identifier)

    return router
