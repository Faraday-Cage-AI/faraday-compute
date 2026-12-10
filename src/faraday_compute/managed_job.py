"""Fence a Kubernetes worker before optimization or model loading.

Kubernetes Jobs may execute a program more than once. A durable exclusive claim on
the shared run volume prevents a replacement pod from repeating paid training.
Recovery must reconcile the original artifact/job; it cannot remove this claim.
"""

import argparse
import os
import sys
from pathlib import Path

from .model_snapshot import plain_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", required=True, choices=["training", "candidate"])
    parser.add_argument("--claims", required=True, type=Path)
    parser.add_argument("worker_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    claims = plain_path(args.claims)
    fd = os.open(
        claims / f"{args.role}.started", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "wb") as stream:
        stream.write(b"started\n")
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(claims, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    module = "training" if args.role == "training" else "trained_serving"
    worker_args = args.worker_args[1:] if args.worker_args[:1] == ["--"] else args.worker_args
    os.execv(sys.executable, [sys.executable, "-m", f"faraday_compute.{module}", *worker_args])


if __name__ == "__main__":
    main()
