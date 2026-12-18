"""Isolated local model evaluation. The parent publishes only a complete paired result."""

import os
import signal
import sys
from pathlib import Path

from ..config import Settings
from ..training_drafts import TrainingDrafts
from .api import Improvements
from .final import FinalTests, evaluate


def main():
    os.umask(0o077)
    data, tenant, key = sys.argv[1:]
    service = Improvements(TrainingDrafts(Settings(data_dir=Path(data), tenant=tenant)))
    record = FinalTests(service).record(key)
    if record is None or record.state != "running":
        raise SystemExit(1)
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(record.plan.timeout_seconds)
    result = evaluate(service, record.plan)
    with (service.root / key / "final-scores.json").open("x") as handle:
        handle.write(result.model_dump_json())


if __name__ == "__main__":
    main()
