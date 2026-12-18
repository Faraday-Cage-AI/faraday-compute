"""Run an independent, reversible local trial on each approved dataset."""

import fcntl
import os
import threading
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ..learning_models import Digest
from ..store import Conflict
from .choices import Select
from .prediction import Evaluation, Probe, predict
from .runs import LocalRuns, PreviewNames, StartDataset, adapter_file, call


class DatasetLabs:
    """Keep one live handle, no cache of customer inputs. All trials share the GPU lease."""

    def __init__(self, source, controller):
        self.source = source
        self.settings = source.settings
        self.controller = controller
        self.runs = controller.runs
        self.lock = threading.RLock()
        self.current = None
        self.owner = None
        self.closed = False

    def open(self):
        if not self.runs.profile:
            # No managed controller in a standalone operator. Hold its installation
            # lock so a second operator cannot adopt a live attempt as interrupted.
            fd = os.open(
                self.settings.data_dir / "managed-controller.lock",
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                0o600,
            )
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                raise
            self.owner = fd

    def accepting(self):
        return not self.closed and (self.owner is not None or self.controller.accepting())

    def close(self):
        with self.lock:
            self.closed = True
            if self.current:
                self.current.close()
            if self.owner is not None:
                os.close(self.owner)
                self.owner = None

    def run(self, dataset_id, operation, *args):
        with self.lock:
            if not self.accepting():
                raise Conflict("This local workspace is restarting.")
            if self.current and self.current.dataset == dataset_id:
                trial = self.current
            else:
                trial = LocalRuns(self.settings, self, source=self.source, dataset=dataset_id)
            if operation == "start":
                if self.current and self.current.process:
                    raise Conflict(
                        "Another dataset is training on this GPU. Wait for it to finish."
                    )
                # Keep the handle even if returning the receipt fails after dispatch.
                self.current = trial
            if operation != "predict":
                return call(getattr(trial, operation), *args)
            if self.runs.profile is not None:
                raise Conflict("Custom inputs are disabled in this synthetic workspace.")
        # A prediction holds the shared GPU lease but leaves status reads responsive.
        return call(predict, trial, *args)


def operator_only(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if getattr(request.state, "workspace_role", "admin") == "viewer":
        raise HTTPException(403, "Ask a workspace operator to run this comparison.")


def receipt(record, summary_only):
    if summary_only:
        record.pop("sample")
        record.pop("label_names", None)
        record.pop("earlier_names", None)
        coverage = record.pop("coverage")
        record["labels_without_dev"] = sum(not row["dev"] for row in coverage)
        record["unseen_dev_rows"] = sum(row["dev"] for row in coverage if not row["train"])
        if result := record["result"]:
            result.pop("rows")
            result.pop("labels")
    return record


def dataset_router(labs):
    router = APIRouter(
        prefix="/v1/local-lora/datasets/{dataset_id}",
        tags=["Local training"],
        dependencies=[Depends(operator_only)],
    )

    @router.get("")
    def preview(dataset_id: Digest, summary_only: bool = False):
        return receipt(labs.run(dataset_id, "status"), summary_only)

    @router.post("/preview")
    def named_preview(dataset_id: Digest, body: PreviewNames, summary_only: bool = False):
        return receipt(labs.run(dataset_id, "status", body), summary_only)

    @router.post("", status_code=202)
    def start(dataset_id: Digest, body: StartDataset, summary_only: bool = False):
        return receipt(labs.run(dataset_id, "start", body), summary_only)

    @router.post("/{identifier}/stop")
    def stop(dataset_id: Digest, identifier: UUID, summary_only: bool = False):
        return receipt(labs.run(dataset_id, "stop", identifier), summary_only)

    @router.post("/{identifier}/select")
    def select(dataset_id: Digest, identifier: UUID, body: Select, summary_only: bool = False):
        return receipt(labs.run(dataset_id, "select", identifier, body), summary_only)

    @router.post("/{identifier}/predict")
    def prediction(dataset_id: Digest, identifier: UUID, body: Probe):
        return labs.run(dataset_id, "predict", identifier, body)

    @router.post("/{identifier}/evaluate")
    def evaluate(dataset_id: Digest, identifier: UUID, body: Evaluation):
        return labs.run(dataset_id, "predict", identifier, body)

    @router.get("/{identifier}/adapter")
    def adapter(dataset_id: Digest, identifier: UUID):
        return adapter_file(labs.run(dataset_id, "adapter", identifier), identifier)

    return router
