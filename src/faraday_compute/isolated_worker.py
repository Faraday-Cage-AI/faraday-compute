"""Start a dedicated offline model worker before importing the training runtime.

Per Datta, Compute build chat, 11 December 2026: fix worker network isolation
and qualify actual LoRA training and inference, with the same boundary for RL.
"""

import argparse
import json
import os
import sys
from pathlib import Path

from .worker_egress import lock_egress


def reject_aws_credentials():
    keys = (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_SECURITY_TOKEN",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN",
        "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
        "AWS_PROFILE",
        "AWS_DEFAULT_PROFILE",
        "AWS_CONFIG_FILE",
    )
    if any(os.environ.get(key) for key in keys):
        raise RuntimeError("AWS credential material must not be mounted in a model worker")
    paths = {
        Path.home() / ".aws/credentials",
        Path("/root/.aws/credentials"),
        Path.home() / ".aws/config",
        Path("/root/.aws/config"),
    }
    if os.environ.get("AWS_SHARED_CREDENTIALS_FILE"):
        paths.add(Path(os.environ["AWS_SHARED_CREDENTIALS_FILE"]))
    for path in paths:
        try:
            exists = path.exists()
        except OSError:
            # Unreadable credentials are not an available credential source.
            continue
        if exists:
            raise RuntimeError("AWS credential files must not be mounted in a model worker")


def main():
    parser = argparse.ArgumentParser(description="Start an offline, isolated model process")
    parser.add_argument("worker", choices=("train", "serve"))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    reject_aws_credentials()
    proof = lock_egress()
    print(json.dumps({"worker_socket_restriction": proof}), file=sys.stderr, flush=True)
    arguments = args.arguments[1:] if args.arguments[:1] == ["--"] else args.arguments
    sys.argv = [sys.argv[0], *arguments]
    if args.worker == "train":
        from .training import main as run
    else:
        from .trained_serving import main as run
    run()


if __name__ == "__main__":
    main()
