"""Worker side of the Go-to-Python execution contract (docs/execution-contract.md).

The Go operator starts ``python -m faraday_compute.exec_worker --workdir DIR`` with a
clean environment. The worker reads ``DIR/request.json`` and speaks one JSON object per
line on the original standard output: zero or more ``progress`` events, then exactly one
``result`` or ``failure`` event. Anything the libraries print goes to standard error.
Failure codes are the contract's; the Go side decides which of them are worth retrying.
"""

import argparse
import asyncio
import importlib.metadata
import json
import os
import re
import signal
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

CONTRACT_VERSION = 1
KINDS = ("cpu_trial", "harbor_check")
MAX_REQUEST_BYTES = 1024 * 1024
DIGEST = re.compile(r"[a-f0-9]{64}")
IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class Canceled(BaseException):
    """Raised by the SIGTERM handler. BaseException so no library swallows it."""


class Events:
    def __init__(self, stream):
        self.stream = stream
        self.seq = 0

    def emit(self, event):
        line = json.dumps(event, separators=(",", ":"), allow_nan=False, ensure_ascii=True)
        self.stream.write(line + "\n")
        self.stream.flush()

    def progress(self, stage, completed, total, message=None):
        self.seq += 1
        event = {
            "v": CONTRACT_VERSION,
            "type": "progress",
            "seq": self.seq,
            "stage": stage,
            "completed": completed,
            "total": total,
        }
        if message:
            event["message"] = message[:200]
        self.emit(event)

    def result(self, value):
        self.emit({"v": CONTRACT_VERSION, "type": "result", "result": value})

    def failure(self, code, message):
        self.emit(
            {
                "v": CONTRACT_VERSION,
                "type": "failure",
                "code": code,
                "message": " ".join(str(message).split())[:500] or code,
            }
        )


def load_request(workdir):
    path = workdir / "request.json"
    try:
        size = path.stat().st_size
        if size > MAX_REQUEST_BYTES:
            raise Failure("invalid_request", "The request is too large")
        request = json.loads(path.read_bytes())
    except Failure:
        raise
    except (OSError, ValueError):
        raise Failure("invalid_request", "The request file is missing or is not JSON") from None
    if not isinstance(request, dict):
        raise Failure("invalid_request", "The request must be a JSON object")
    version = request.get("v")
    if type(version) is not int or version != CONTRACT_VERSION:
        raise Failure("unsupported_contract", f"This worker speaks version {CONTRACT_VERSION}")
    kind = request.get("kind")
    if kind not in KINDS:
        raise Failure("unsupported_kind", "Unknown job kind")
    for key in ("job_id", "tenant", "data_dir"):
        if not isinstance(request.get(key), str) or not request[key]:
            raise Failure("invalid_request", f"{key} is required")
    for key in ("generation", "attempt"):
        if type(request.get(key)) is not int or request[key] < 1:
            raise Failure("invalid_request", f"{key} must be a positive integer")
    if not IDENT.fullmatch(request["tenant"]) or not Path(request["data_dir"]).is_absolute():
        raise Failure("invalid_request", "tenant or data_dir is invalid")
    artifacts = request.get("artifacts")
    if not isinstance(artifacts, list) or not 1 <= len(artifacts) <= 8:
        raise Failure("invalid_request", "Between one and eight artifacts are required")
    for ref in artifacts:
        if (
            not isinstance(ref, dict)
            or ref.get("kind") not in ("snapshots", "datasets", "environments")
            or not isinstance(ref.get("id"), str)
            or not DIGEST.fullmatch(ref["id"])
            or not isinstance(ref.get("files"), dict)
            or not ref["files"]
            or not all(
                isinstance(k, str) and isinstance(v, str) and DIGEST.fullmatch(v)
                for k, v in ref["files"].items()
            )
        ):
            raise Failure("invalid_request", "An artifact reference is invalid")
    if not isinstance(request.get("inputs"), dict):
        raise Failure("invalid_request", "inputs must be an object")
    return request


def verify_artifacts(request):
    """Open every referenced artifact and compare its file digests with the reference."""
    from .environment_data import EnvironmentStore

    store = EnvironmentStore(Path(request["data_dir"]) / request["tenant"] / "sources")
    manifests = {}
    for ref in request["artifacts"]:
        try:
            manifest = store.load(ref["kind"], ref["id"])
        except FileNotFoundError:
            raise Failure("artifact_missing", f"{ref['kind']} {ref['id']} was not found") from None
        except (ValueError, OSError) as error:
            raise Failure("artifact_mismatch", f"{ref['kind']} {ref['id']} is invalid") from error
        if manifest.get("files") != ref["files"]:
            raise Failure("artifact_mismatch", f"{ref['kind']} {ref['id']} changed")
        manifests[(ref["kind"], ref["id"])] = manifest
    return store, manifests


@contextmanager
def database_outage_retryable():
    """Opening the store connects and checks the schema, which can fail before any check runs."""
    from .db import DatabaseError

    try:
        yield
    except DatabaseError:
        raise Failure("runtime_unavailable", "The database is unavailable") from None


class Approval:
    """Live source approval, checked before the job runs and again before its result is sent.

    Digests only prove the files are unchanged. Withdrawal lives in the database, so a
    saved environment can still pass every digest check after its upload was withdrawn.
    This is the same recheck the in-process routes make around a worker. Whether this
    workspace may train on the data at all (managed profile, upload policy) is decided
    by the caller before it queues the job.
    """

    def __init__(self, request, store):
        from .config import Settings
        from .source_eligibility import SourceEligibility

        self.store = store
        self.ref = next(r for r in request["artifacts"] if r["kind"] == "environments")
        settings = Settings(data_dir=Path(request["data_dir"]), tenant=request["tenant"])
        self.eligibility = SourceEligibility(settings)

    def check(self):
        try:
            fresh = self.store.load("environments", self.ref["id"])
        except (FileNotFoundError, ValueError, OSError):
            raise Failure("artifact_mismatch", "The environment changed during the job") from None
        if fresh.get("files") != self.ref["files"]:
            raise Failure("artifact_mismatch", "The environment changed during the job")
        status = self.eligibility.inspect(fresh)
        if status["state"] == "unavailable":
            # The database could not be reached: a later attempt may succeed.
            raise Failure("runtime_unavailable", status["reason"])
        if not status["usable"]:
            raise Failure("input_rejected", status["reason"])


def single_environment(request, manifests):
    found = [ref for ref in request["artifacts"] if ref["kind"] == "environments"]
    if len(found) != 1:
        raise Failure("invalid_request", "Reference exactly one environment")
    return found[0]["id"], manifests[("environments", found[0]["id"])]


def cpu_trial(request, events, store, manifests):
    from pydantic import ValidationError

    from . import cpu_trial as trial
    from .store import Conflict

    identifier, manifest = single_environment(request, manifests)
    try:
        spec = trial.TrialRequest.model_validate(request["inputs"])
    except ValidationError as error:
        raise Failure("invalid_request", f"{error.error_count()} invalid input field(s)") from None
    if not manifest.get("dataset_id"):
        raise Failure("input_rejected", "The environment has no source dataset")
    package = {
        "id": identifier,
        "dataset_id": manifest["dataset_id"],
        "files": manifest["files"],
        "counts": manifest["counts"],
        "metric": manifest["metric"],
        "evidence_kind": manifest["evidence_kind"],
    }
    events.progress("fit_and_score", 1, 3, "Fitting on training rows")
    try:
        return trial.run(SimpleNamespace(artifacts=store), package, spec)
    except (Conflict, ValueError) as error:
        raise Failure("input_rejected", str(error)) from None


def harbor_check(request, events, store, manifests):
    from . import harbor_bridge

    identifier, manifest = single_environment(request, manifests)
    inputs = request["inputs"]
    split, task_ids = inputs.get("split"), inputs.get("task_ids")
    if split not in ("train", "dev", "test"):
        raise Failure("invalid_request", "split must be train, dev or test")
    if (
        not isinstance(task_ids, list)
        or not 1 <= len(task_ids) <= harbor_bridge.MAX_CASES
        or len(set(map(str, task_ids))) != len(task_ids)
        or not all(isinstance(t, str) and t for t in task_ids)
    ):
        raise Failure("invalid_request", "task_ids must name 1 to 10 distinct tasks")
    if not harbor_bridge.runtime_available():
        raise Failure("runtime_unavailable", f"harbor=={harbor_bridge.HARBOR_VERSION} is required")
    dataset = manifest["files"].get(f"{split}.tasks.jsonl")
    known = {task["id"] for task in store.tasks(identifier, split)}
    if dataset is None or not set(task_ids) <= known:
        raise Failure("input_rejected", "A task is not in the selected partition")

    root = Path(request["workdir"]) / "harbor"
    root.mkdir()
    (root / "request.json").write_text(
        json.dumps(
            {
                "data_dir": request["data_dir"],
                "tenant": request["tenant"],
                "environment_id": identifier,
                "split": split,
                "dataset_sha256": dataset,
                "task_ids": task_ids,
            }
        )
    )
    from . import harbor_worker

    events.progress("run_harbor", 1, 3, f"Running {len(task_ids)} Harbor task(s)")
    try:
        result = asyncio.run(harbor_worker.check(root))
    except (ValueError, OSError) as error:
        raise Failure("input_rejected", str(error)) from None
    except (ImportError, importlib.metadata.PackageNotFoundError):
        raise Failure("runtime_unavailable", "The Harbor runtime failed to import") from None
    return {
        **result,
        "environment_id": identifier,
        "split": split,
        "dataset_sha256": dataset,
        "checked": len(task_ids),
    }


HANDLERS = {"cpu_trial": cpu_trial, "harbor_check": harbor_check}


def run(workdir, events):
    request = load_request(workdir)
    request["workdir"] = str(workdir)
    events.progress("verify_artifacts", 0, 3, "Verifying artifacts")
    store, manifests = verify_artifacts(request)
    with database_outage_retryable():
        approval = Approval(request, store)
        approval.check()
    result = HANDLERS[request["kind"]](request, events, store, manifests)
    # An approval withdrawn while the job ran must not leave a result behind.
    with database_outage_retryable():
        approval.check()
    events.progress("finish", 3, 3)
    events.result(result)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run one Go-dispatched job")
    parser.add_argument("--workdir", required=True, type=Path)
    args = parser.parse_args(argv)
    # Keep the event stream clean: libraries write to stdout, events to a private copy.
    events = Events(os.fdopen(os.dup(1), "w", encoding="utf-8"))
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    def stop(signum, frame):
        raise Canceled

    signal.signal(signal.SIGTERM, stop)
    # Harbor enables telemetry on import unless these are set first.
    os.environ.update(HARBOR_TELEMETRY="off", DO_NOT_TRACK="1")
    try:
        run(args.workdir, events)
    except Canceled:
        events.failure("canceled", "The job was canceled")
        return 1
    except Failure as failure:
        events.failure(failure.code, failure.message)
        return 1
    except Exception as error:
        # The type name helps triage; the text may carry customer data, so it stays off the wire.
        print(f"worker error: {error!r}", file=sys.stderr)
        events.failure("internal", f"Unexpected {type(error).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
