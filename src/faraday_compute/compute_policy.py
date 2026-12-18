"""Host-level placement policy, independent of workspace and API credentials."""

import os
from pathlib import Path

from .store import Conflict

CLOUD_REQUIRED = "Local training is disabled. Connect an approved AWS SageMaker training profile."


def _marker() -> Path:
    # Worker launchers can use a temporary HOME or a scrubbed environment.
    try:
        import pwd

        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (KeyError, ImportError):
        # Containers can run under numeric UIDs without a passwd record.
        home = Path.home()
    return home / ".config/faraday-compute/cloud-only"


def cloud_only() -> bool:
    """Either restriction is sufficient. A launcher cannot unset a host restriction."""
    if os.getenv("FARADAY_CLOUD_ONLY", "").strip().lower() not in {"", "0", "false"}:
        return True
    try:
        _marker().lstat()
    except FileNotFoundError:
        return False
    except (OSError, RuntimeError):
        # Unreadable policy paths must not enable local compute.
        return True
    return True


def require_local_compute() -> None:
    if cloud_only():
        raise Conflict(CLOUD_REQUIRED)
