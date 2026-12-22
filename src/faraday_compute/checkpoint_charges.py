"""Report the operator's serving receipt independently from rate × elapsed time."""

from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Annotated, Literal

from pydantic import Field, StrictInt, model_validator

from .compute_holds import hold_status
from .learning_models import Contract
from .ledger_pages import Amount
from .store import Conflict


class ServingCharge(Contract):
    run_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    scope: Literal["session", "evaluation"]
    status: Literal["active", "needs_cleanup", "needs_evidence", "recorded"]
    held_usd: Amount
    recorded_charge_usd: Amount | None
    revision: StrictInt = Field(ge=0, le=2**53 - 1)

    @model_validator(mode="after")
    def consistent(self):
        recorded = self.status == "recorded"
        if (
            recorded != (self.recorded_charge_usd is not None)
            or recorded != (self.revision > 0)
            or (recorded and self.held_usd != "0.000000")
        ):
            raise ValueError("Inconsistent serving charge")
        return self

    def per_correct(self, passed):
        if self.scope != "evaluation" or self.recorded_charge_usd is None or not passed:
            return None
        # Same eleven decimal places as the timing-based figures, rounded once.
        with localcontext() as ctx:
            ctx.prec = 48
            cost = (Decimal(self.recorded_charge_usd) / passed).quantize(
                Decimal("1e-11"), rounding=ROUND_HALF_UP
            )
        return format(cost, "f")


def serving_charge(run):
    """Per Datta, Roma FC-19 and FC-53, Dec 22, 2026. Use only this evaluation's ledger."""
    rows = [row for row in run["compute"] if row["stage"] == "serving"]
    if not rows:
        return None  # Historical export without a matching reservation.
    if len(rows) != 1:
        raise Conflict("Duplicate serving receipt")
    row = rows[0]
    status = hold_status(run["phase"], run["result"].get("cleanup_complete"))
    if row["recorded_charge_usd"] is not None:
        if status != "needs_evidence":
            raise Conflict("Serving charge recorded before cleanup")
        status = "recorded"
    elif row["held_usd"] != row["reserved_usd"]:
        raise Conflict("Inconsistent serving reservation")
    # Only a zero-request session is guaranteed to have stopped after grading.
    # A published endpoint can also incur unrelated traffic and idle charges.
    requests = run["request"].get("serving_requests")
    isolated = type(requests) is int and requests == 0 and not run["result"].get("endpoint")
    return ServingCharge(
        run_id=run["id"],
        scope="evaluation" if isolated else "session",
        status=status,
        held_usd=row["held_usd"],
        recorded_charge_usd=row["recorded_charge_usd"],
        revision=row["revision"],
    )
