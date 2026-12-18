"""One local GPU job per home operator. The managed controller owns the installation lock."""

import fcntl
import os
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StrictBool

from ..learning_models import Contract, Digest
from ..managed_files import read_file, write_once
from ..model_snapshot import plain_path
from ..store import Conflict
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


class Attempt(Contract):
    run_id: UUID
    started_at: datetime
    status: Literal["running", "stopped", "failed", "completed", "interrupted", "timed_out"]
    seconds: float = Field(default=0, ge=0, allow_inf_nan=False)


class History(Contract):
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
            raise Conflict("A previous local worker is still shutting down.") from None
        yield fd
    finally:
        os.close(fd)


def start_worker(python: Path, directory: Path, lease: int):
    # Never pass the operator environment, API keys, model paths or request payloads.
    return subprocess.Popen(
        [str(python), "-I", "-m", "faraday_compute.local_lora.worker"],
        cwd=directory,
        pass_fds=(lease,),
        env={
            "LOCAL_LORA_LEASE": str(lease),
            "HOME": str(Path.home()),
            "LOCAL_LORA_RECIPE": PIN,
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
    def __init__(self, settings, controller):
        self.python = settings.local_lora_python
        self.controller = controller
        self.root = plain_path(
            settings.data_dir.resolve() / "local-lora" / digest(settings.tenant.encode())
        )
        self.record = self.root / "history.json"
        self.lock = threading.RLock()
        self.process = None
        self.thread = None
        self.closed = False

    def _history(self):
        try:
            history = History.model_validate_json(read_file(self.record, 4096))
        except FileNotFoundError:
            return History()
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
                    with gpu_lease(self.root):
                        self._discard_interrupted(history)
            except (OSError, ValueError):
                # A busy lease or damaged optional lab must not block other workspace
                # services. Reads and new admissions still verify the receipt.
                return

    def _save(self, history):
        tmp = self.root / (uuid4().hex + ".tmp")
        write_once(tmp, history.model_dump_json().encode())
        tmp.replace(self.record)

    def _verified(self, identifier):
        folder = self.root / identifier.hex
        report = Report.model_validate_json(read_file(folder / "report.json", 65536))
        data = read_file(folder / "adapter.safetensors", MAX_ADAPTER)
        if report.recipe_sha256 != PIN or not data or digest(data) != report.adapter_sha256:
            raise ValueError("Adapter mismatch")
        return report, data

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

    def status(self):
        with self.lock:
            history = self._history()
            current = history.attempt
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
            if history.result_id:
                report, _ = self._verified(history.result_id)
                result = compare(report)
            return {
                "ready": self._ready(),
                "recipe": RECIPE,
                "sample": examples()[-2:],
                "recipe_sha256": PIN,
                **history.model_dump(mode="json"),
                "progress": progress.model_dump() if progress else None,
                "result": result,
            }

    def start(self, body):
        with self.lock:
            history = self._history()
            last = history.attempt.run_id if history.attempt else None
            if not body.approved or body.recipe_sha256 != PIN:
                raise Conflict("Review this local recipe before training.")
            if self.process or last != body.previous_id or body.run_id in {last, history.result_id}:
                raise Conflict("Training changed. Refresh to check the latest run.")
            if not self._ready():
                raise Conflict("Check the local MLX environment and cached Qwen3-4B weights.")
            examples()
            examples(audit=True)
            # Verify the previous export before launching so a corrupt receipt cannot
            # hide a successful dispatch behind an error response.
            if history.result_id:
                self._verified(history.result_id)
            with gpu_lease(self.root) as lease:
                self._discard_interrupted(history)
                folder = self.root / body.run_id.hex
                folder.mkdir(mode=0o700, parents=True)
                self.started = time.monotonic()
                history.attempt = Attempt(
                    run_id=body.run_id, started_at=datetime.now(UTC), status="running"
                )
                self._save(history)
                try:
                    self.process = start_worker(self.python, folder, lease)
                    self.thread = threading.Thread(
                        target=self._watch, args=(self.process, history), daemon=True
                    )
                    self.thread.start()
                except (OSError, RuntimeError):
                    if self.process:
                        stop_worker(self.process)
                    self.process = self.thread = None
                    history.attempt.status = "failed"
                    self._save(history)
                    shutil.rmtree(folder, ignore_errors=True)
                    raise Conflict(
                        "The local worker could not start. Check the MLX installation."
                    ) from None
            return self.status()

    def _watch(self, process, history):
        attempt = history.attempt
        previous = history.result_id
        final = "failed"
        try:
            code = process.wait(timeout=LIMIT_SECONDS)
            if code == 0:
                self._verified(attempt.run_id)
                final = "completed"
        except subprocess.TimeoutExpired:
            stop_worker(process)
            final = "timed_out"
        except (ValueError, OSError):
            pass
        finally:
            with self.lock:
                if self.process is process:
                    self.process = None
                    attempt.status = final
                    attempt.seconds = round(time.monotonic() - self.started, 1)
                    if final == "completed":
                        history.result_id = attempt.run_id
                    self._save(history)
                    discard = previous if final == "completed" else attempt.run_id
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
            if self._history().result_id != identifier:
                raise HTTPException(404, "No verified adapter for this run.")
            return self._verified(identifier)[1]


def local_router(lab):
    router = APIRouter(prefix="/v1/local-lora", tags=["Local training"])

    def call(fn, *args):
        try:
            return fn(*args)
        except Conflict:
            raise
        except (ValueError, OSError):
            raise HTTPException(
                503, "Could not verify the local files. Check this installation."
            ) from None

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
        return Response(
            call(lab.adapter, identifier),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="qwen3-{identifier}.safetensors"',
                "Cache-Control": "no-store",
            },
        )

    return router
