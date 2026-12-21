"""Bounded local CPU qualification supervisor; never a cloud/GPU fallback.

The supervisor survives an operator restart, owns its child process group, and
checks a stop marker plus an absolute deadline. Only fixed Faraday worker modules
can be launched. The Kubernetes backend uses pod deadlines instead.
"""

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from .managed_files import read_file
from .model_snapshot import plain_path
from .source_data import encode


def status_file(path, value):
    temporary = path.with_suffix(".pending")
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encode(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def supervise(folder: Path, role: str, deadline: int, command: list[str]):
    folder = plain_path(folder)
    lock = os.open(folder / f"{role}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    process = None
    stop = False

    def stopping(*_):
        nonlocal stop
        stop = True

    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, stopping)
    try:
        marker = folder / f"{role}.started"
        # LocalQualification.observe briefly takes the same lock to verify an
        # exit receipt. Allow up to 310 ms for that reader before the first
        # claim. Never wait for an existing worker or retry its command.
        for attempt in range(6):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt == 5 or marker.exists():
                    raise
                time.sleep(0.01 * (2**attempt))
        # Another supervisor could have claimed the role during the wait.
        started = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(started)
        monotonic_deadline = time.monotonic() + max(0, deadline - time.time())
        environment = {
            "PATH": os.environ.get("PATH", ""),
            "HF_HOME": str(folder / "cache"),
            "HF_DATASETS_CACHE": str(folder / "cache/datasets"),
            "TORCH_HOME": str(folder / "cache/torch"),
            "HF_HUB_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "DO_NOT_TRACK": "1",
            "WANDB_MODE": "disabled",
            "CUDA_VISIBLE_DEVICES": "",
            "OMP_NUM_THREADS": "2",
            "MKL_NUM_THREADS": "2",
            "PYTHONNOUSERSITE": "1",
            "TOKENIZERS_PARALLELISM": "false",
        }
        reason = "completed"
        with (folder / f"{role}.log").open("xb") as log:
            os.chmod(folder / f"{role}.log", 0o600)
            if deadline <= time.time() or (folder / f"{role}.stop").exists():
                reason = "stopped"
            else:
                process = subprocess.Popen(
                    command,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                while process.poll() is None:
                    if stop or (folder / f"{role}.stop").exists():
                        reason = "stopped"
                        break
                    if time.time() >= deadline or time.monotonic() >= monotonic_deadline:
                        reason = "deadline"
                        break
                    time.sleep(0.1)
        if process and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=3)
        return_code = process.returncode if process else None
        status_file(
            folder / f"{role}.status.json",
            {
                "role": role,
                "deadline": deadline,
                "phase": "succeeded" if reason == "completed" and return_code == 0 else "failed",
                "reason": reason,
                "return_code": return_code,
            },
        )
    finally:
        if process and process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=3)
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description="Supervise a bounded synthetic CPU qualification")
    parser.add_argument("--folder", required=True, type=Path)
    parser.add_argument("--role", choices=["training", "candidate"], required=True)
    parser.add_argument("--deadline", type=int, required=True)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    folder = plain_path(args.folder)
    if args.role == "training":
        command = [
            sys.executable,
            "-m",
            "faraday_compute.training",
            "--config",
            str(folder / "control/training.json"),
        ]
    else:
        if args.token_file is None or args.port is None or not 1 <= args.port <= 65535:
            raise ValueError("Candidate qualification requires its private token and loopback port")
        receipt = json.loads(read_file(folder / "control/candidate.json"))
        command = [
            sys.executable,
            "-m",
            "faraday_compute.trained_serving",
            "--artifact",
            str(folder / "output"),
            "--binding",
            str(folder / "control/binding.json"),
            "--sha256",
            receipt["artifact_sha256"],
            "--limits",
            str(folder / "control/limits.json"),
            "--token-file",
            str(plain_path(args.token_file)),
            "--host",
            "127.0.0.1",
            "--port",
            str(args.port),
        ]
    supervise(folder, args.role, args.deadline, command)


if __name__ == "__main__":
    main()
