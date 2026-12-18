"""Fixed recovery messages shared by Studio and MCP. Never include operator data."""

from typing import Literal

from ..store import Conflict

WORKER_HEADER = "X-Faraday-Local-Worker"
WORKER_HINTS = {
    "busy": "The local GPU is busy. Wait for the current worker to finish, then check the run.",
    "prediction_timeout": (
        "Local prediction timed out. No retry was started. "
        "Check the run and try a smaller batch when the GPU is free."
    ),
}


class LocalWorkerConflict(Conflict):
    def __init__(self, reason: Literal["busy", "prediction_timeout"]):
        self.reason = reason
        super().__init__(WORKER_HINTS[reason])
