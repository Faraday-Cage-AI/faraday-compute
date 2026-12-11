"""Small authenticated loopback/storage probe, with no CLI or third-party imports.

Run as ``python -m faraday_compute.health_probe`` from container exec probes.
Do not import the application here: CLI startup can consume the probe deadline.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import tempfile
from pathlib import Path

from .config import Settings


def check_storage(directory: Path):
    """Require a committed write and reject an unfinished restore."""
    if (directory / ".restore-in-progress").exists():
        raise ValueError("An incomplete restore must be resolved before starting the operator")
    with tempfile.TemporaryFile(dir=directory) as stream:
        stream.write(b"faraday-storage-check\n")
        stream.flush()
        os.fsync(stream.fileno())


def _check(settings: Settings, port: int, path: str):
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    if len(settings.token) < 32:
        raise ValueError("An operator token is required")
    # HTTPConnection ignores proxy environment variables. The bearer credential
    # only goes to the fixed loopback destination, even if it returns a redirect.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", path, headers={"Authorization": f"Bearer {settings.token}"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Operator is not ready")
        body = response.read(4097)
        if len(body) > 4096:
            raise ValueError("Invalid health response")
        health = json.loads(body)
        if not isinstance(health, dict) or health.get("status") != "ok":
            raise ValueError("Operator is not ready")
    finally:
        connection.close()
    check_storage(settings.data_dir)


def check_ready(settings: Settings, port: int = 8080):
    """Require an operator accepting work and durable storage; never redirect."""
    _check(settings, port, "/healthz")


def check_alive(settings: Settings, port: int = 8080):
    """Keep an operator alive while accepted work drains during termination."""
    _check(settings, port, "/livez")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check local operator health and storage")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument(
        "--live", action="store_true", help="Check liveness, including while draining"
    )
    args = parser.parse_args(argv)
    try:
        (check_alive if args.live else check_ready)(Settings.from_env(), args.port)
    except (OSError, ValueError, http.client.HTTPException):
        # Probe errors can include credential-file paths, socket details or bad
        # response content. Kubernetes events need only the readiness result.
        print("not ready", file=sys.stderr)
        return 1
    print("ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
