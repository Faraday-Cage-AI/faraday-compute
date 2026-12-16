"""A bounded provider wait, never an instruction to replay uncertain work."""

from .store import Conflict


class PlacementMismatch(Conflict):
    """The provider confirmed ownership but did not verify the requested hardware."""


class ProviderWait(Exception):
    def __init__(self, *, retry_create=False):
        self.retry_create = retry_create
        super().__init__("Waiting for AWS to confirm the operation")


class ShutdownGuardLost(Exception):
    """The provider no longer has the original enabled stop schedule."""
