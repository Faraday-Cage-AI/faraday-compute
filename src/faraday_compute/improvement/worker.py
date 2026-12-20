"""Single-host offline improvement worker. Only aggregate results cross the API."""

import os
import shutil
import signal
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..config import Settings
from ..source_data import encode
from ..store import Conflict
from ..training_drafts import TrainingDrafts
from .contracts import Request, Run
from .inputs import resolve
from .local import Local
from .search import optimize


def write(directory, run):
    with NamedTemporaryFile(dir=directory, delete=False) as temp:
        temp.write(encode(run.model_dump(mode="json")))
    os.replace(temp.name, directory / "progress.json")


def prune(directory, keep=None):
    for folder in directory.glob("trial-*"):
        if folder.name != f"trial-{keep}":
            shutil.rmtree(folder)


def fail(directory, run, reason):
    run.state = "timed_out" if reason == "timeout" else "failed"
    run.phase, run.active_trial, run.stop = "finished", None, reason
    run.recommended_trial, run.artifact_sha256 = None, None
    write(directory, run)
    prune(directory)


def work(drafts, directory, run):
    request = Request.model_validate(run.plan.model_dump(include=set(Request.model_fields)))

    def check():
        current = resolve(drafts, request)
        if current.plan != run.plan:
            raise Conflict("Reviewed plan changed")
        return current

    try:
        runner = Local(check(), directory, check)
        optimize(run, runner, lambda value: write(directory, value))
        check()
        prune(directory, run.recommended_trial)
        # The supervisor publishes this only after the process exits successfully.
        (directory / "result.json").write_bytes(encode(run.model_dump(mode="json")))
    except (Conflict, KeyError, FileNotFoundError):
        fail(directory, run, "source_changed")
    except Exception:
        # Exceptions from the ML stack can contain prompts and local paths.
        fail(directory, run, "model_error")
        raise


if __name__ == "__main__":
    os.umask(0o077)
    data, tenant, key = sys.argv[1:]
    directory = Path(data) / tenant / "improvements" / key
    run = Run.model_validate_json((directory / "progress.json").read_bytes())
    if run.plan.run_id != key or run.state != "running" or run.phase != "queued":
        raise SystemExit(1)
    # Backstop the parent timeout, including if the API process exits.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(run.plan.timeout_seconds)
    work(TrainingDrafts(Settings(data_dir=Path(data), tenant=tenant)), directory, run)
