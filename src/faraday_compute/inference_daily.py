"""A transactional daily index for shared inference and monthly budget checks.

The receipt and event tables remain authoritative. The ``inference_receipt_values``
view defines one contribution for each reservation, including unresolved holds with
no date. Triggers created by the workspace migration replace just the touched
requests' contributions, so any writer keeps the index current.
"""

from .store import Conflict

FIELDS = (
    "requests",
    "pending",
    "missing",
    "unknown_estimates",
    "reviews",
    "held_units",
    "held_fraction",
    "charged_units",
    "charged_fraction",
    "invalid",
)
_FIELDS_SQL = ", ".join(FIELDS)
TABLES = ("inference_budget_reservations", "inference_requests", "inference_budget_events")


def ready(db):
    # A truncated index must never create new headroom. Raw receipts serve reads until
    # the next writer repairs it.
    return bool(
        db.execute("""
        SELECT (SELECT count(*) FROM inference_budget_reservations) =
               (SELECT COALESCE(sum(requests),0) FROM inference_budget_days)
    """).fetchone()[0]
    )


def rebuild(db):
    """Recompute every bucket from the receipts, inside the caller's write transaction."""
    totals = ", ".join(f"SUM({f})" for f in FIELDS)
    db.execute("DELETE FROM inference_previous_values")
    db.execute("DELETE FROM inference_touched_requests")
    db.execute("DELETE FROM inference_budget_days")
    db.execute(
        f"INSERT INTO inference_budget_days(budget,day,{_FIELDS_SQL}) "
        f"SELECT budget,day,{totals} FROM inference_receipt_values GROUP BY budget,day"
    )


def install(db):
    """Repair once, atomically. A partial index is never used."""
    if not ready(db):
        begin_write(db)


def begin_write(db):
    """Check once per writer transaction, including a packed settlement.

    Raw reads tolerate missing buckets, but applying deltas to a partial index
    could double-count a hold or underflow on a later correction. Restore it
    from the receipts before any mutation and roll back with the caller.
    """
    db.execute("BEGIN IMMEDIATE")
    if not ready(db):
        rebuild(db)


def _money(row, name):
    if row["invalid"]:
        raise Conflict("Incomplete workspace budget accounting. Ask the operator to review.")
    return row[name + "_units"] * 1_000_000 + row[name + "_fraction"]


def usage(db, budget):
    counts = dict(
        held=0, charged=0, requests=0, pending=0, missing=0, unknown_estimates=0, reviews=0
    )
    for row in db.execute("SELECT * FROM inference_budget_days WHERE budget=?", (budget,)):
        for key in ("requests", "pending", "missing", "unknown_estimates", "reviews"):
            counts[key] += row[key]
        counts["held"] += _money(row, "held")
        counts["charged"] += _money(row, "charged")
    return counts


def monthly(db, start):
    """Holds survive resets. Corrected charges count on their latest posting date."""
    day = start.isoformat()
    for row in db.execute(
        """SELECT d.*, json_extract(b.body,'$.config.project') project
           FROM inference_budget_days d LEFT JOIN inference_budgets b ON b.name=d.budget
           WHERE requests>0 AND (day>=? OR held_units>0 OR held_fraction>0 OR invalid>0)""",
        (day,),
    ):
        held = _money(row, "held")
        if held:
            yield row["project"], "inference", held, None
        if row["day"] >= day:
            yield row["project"], "inference", 0, _money(row, "charged")
