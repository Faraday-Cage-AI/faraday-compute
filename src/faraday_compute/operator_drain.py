"""Authenticated loopback pre-stop hook. No CLI or third-party startup cost."""

from __future__ import annotations

import argparse
import http.client
import json
import sys
import time

from .config import Settings

# Allow the longest inference stream (120s plus AWS credential setup), followed
# by controller reconciliation and shutdown. These are separate time budgets.
REQUEST_GRACE_SECONDS = 200
TERMINATION_GRACE_SECONDS = 360
DRAIN_PROPAGATION_SECONDS = 5


def begin_drain(settings: Settings, port: int = 8080):
    """Stop new API writes. Credentials only go to fixed loopback; no redirects."""
    if not 1 <= port <= 65535 or len(settings.token) < 32:
        raise ValueError("A valid operator port and credential are required")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request(
            "POST",
            "/v1/operator/drain",
            body=b"",
            headers={"Authorization": f"Bearer {settings.token}"},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Operator did not accept draining")
        body = response.read(4097)
        if len(body) > 4096 or json.loads(body) != {"status": "draining"}:
            raise ValueError("Invalid drain response")
    finally:
        connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Drain this operator before termination")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    try:
        begin_drain(Settings.from_env(), args.port)
    except (OSError, ValueError, http.client.HTTPException):
        print("drain failed", file=sys.stderr)
        return 1
    # Give endpoint removal time to propagate before the runtime sends SIGTERM.
    # This is a bounded handover delay, not an availability guarantee.
    time.sleep(DRAIN_PROPAGATION_SECONDS)
    print("draining")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
