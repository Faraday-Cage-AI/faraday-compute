"""Read the runs that can use one request budget without talking to a provider.

Per Datta's Dec 21, 2026 product brief after the 15:13 ET engineering call,
show the account that owns the job. The operator cannot verify provider credits.
"""

from typing import Literal

from pydantic import Field, StrictBool, model_validator

from .customer_compute import CustomerCompute
from .inference_budget import USD, BudgetLedger
from .learning_models import Contract, Name
from .ledger_pages import Amount
from .managed_runs import compute_estimates
from .managed_serving import idle_deadline
from .managed_store import TERMINAL, TRANSITIONS
from .models import Slug
from .store import Conflict

# A profile permits at most eight simultaneous runs. Bound the work even during
# recovery of earlier profiles. Never turn an incomplete check into an empty list.
LIMIT = 100


class BudgetSession(Contract):
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: Slug
    model: Name
    phase: str
    stop_requested: StrictBool
    serving_hold_usd: Amount
    customer_compute: CustomerCompute | None = None
    hourly_usd: USD | None = None
    rate_basis: Literal["instance", "cluster", "ceiling"] | None = None
    expires_at: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    idle_expires_at: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check(self):
        if self.phase not in TRANSITIONS or (self.hourly_usd is None) != (self.rate_basis is None):
            raise ValueError("Unexpected managed session")
        return self


class BudgetSessions(Contract):
    budget: Name
    project: Name
    items: list[BudgetSession] = Field(max_length=LIMIT)


def _item(db, run, profile):
    owner = profile.customer_cloud.summary() if profile.customer_cloud else None
    if owner != run.get("customer_compute"):
        raise Conflict("Check the original compute account for this run.")
    endpoint = run["result"].get("endpoint", {}).get("model")
    if endpoint or run["phase"] == "serving":
        # The endpoint name alone is never sufficient to identify a run.
        if (
            not endpoint
            or not db.execute(
                "SELECT 1 FROM managed_endpoints m JOIN inference_budget_bindings b "
                "ON m.endpoint=b.endpoint WHERE m.run_id=? AND m.endpoint=? AND b.budget=?",
                (run["id"], endpoint, profile.inference_budget),
            ).fetchone()
        ):
            raise Conflict("Check the budget binding for this session.")
    usage = compute_estimates(run).get("serving", {})
    price = {}
    if rate := usage.get("hourly_usd"):
        basis = "cluster" if usage.get("basis") == "kubernetes_job" else "instance"
        price = {"hourly_usd": rate, "rate_basis": basis}
    elif profile.compute.full_hourly_usd:
        price = {"hourly_usd": profile.compute.full_hourly_usd, "rate_basis": "ceiling"}
    [hold] = [h for h in run["compute"] if h["stage"] == "serving"]
    return BudgetSession(
        run_id=run["id"],
        name=run["request"]["name"],
        model=run["request"]["model"],
        phase=run["phase"],
        stop_requested=run["stop_requested"],
        serving_hold_usd=hold["held_usd"],
        customer_compute=owner,
        expires_at=run["result"].get("lease_expires_at"),
        idle_expires_at=idle_deadline(db, run),
        **price,
    )


def budget_sessions(journal, name):
    with journal.store.connection() as db:
        db.execute("BEGIN")
        budget = BudgetLedger.definition(db, name)
        project = budget["config"]["project"]
        # Use the run's immutable profile, including before endpoint publication
        # and during cleanup. The currently loaded profile can be different.
        marks = ",".join("?" for _ in TERMINAL)
        rows = db.execute(
            f"SELECT id FROM managed_runs WHERE tenant=? AND phase NOT IN ({marks}) "
            "ORDER BY rowid DESC LIMIT ?",
            (journal.tenant, *TERMINAL, LIMIT + 1),
        ).fetchall()
        if len(rows) > LIMIT:
            raise Conflict("Too many active runs to verify. Review compute usage.")
        items = []
        try:
            for row in rows:
                run = journal.get(row["id"], db)
                request = run["request"]
                if not request["serving_requests"] or request["recipe"]["method"] == "reward":
                    continue
                profile = journal.saved_profile(db, run)
                if profile.inference_budget != name:
                    continue
                if profile.project != project:
                    raise Conflict("Check the project for this budget.")
                items.append(_item(db, run, profile))
            return BudgetSessions(budget=name, project=project, items=items)
        except Conflict:
            raise
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Conflict("Could not verify managed sessions for this budget.") from None
