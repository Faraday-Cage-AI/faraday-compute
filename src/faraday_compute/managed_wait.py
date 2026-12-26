"""A bounded provider wait, never an instruction to replay uncertain work."""

from dataclasses import dataclass

from .store import Conflict


@dataclass(frozen=True)
class StoppedTraining:
    """Cleanup completed and the provider supplied a positive final training meter."""

    status: str
    instance: str
    seconds: int


class PlacementMismatch(Conflict):
    """The provider confirmed ownership but did not verify the requested hardware."""


class ProviderWait(Exception):
    def __init__(self, *, retry_create=False):
        self.retry_create = retry_create
        super().__init__("Waiting for AWS to confirm the operation")


class QuotaWait(ProviderWait):
    """SageMaker explicitly rejected the create before accepting any work."""

    def __init__(self):
        super().__init__(retry_create=True)


class ShutdownGuardLost(Exception):
    """The provider no longer has the original enabled stop schedule."""
