"""A transactional daily index for shared inference and monthly budget checks.

The receipt and event tables remain authoritative. The view below defines one
contribution for each reservation, including unresolved holds with no date.
A change in any of the three tables replaces just that request's contribution.
SQLite serializes writers, including callers on older versions of the operator.
"""

from .store import Conflict

# Split whole dollars and fractional microdollars before summing. Even 10,000
# legal $1B corrections can overflow a signed 64-bit SUM of microdollars.
_VIEW = """
    SELECT b.request_id, b.budget,
           COALESCE((SELECT substr(MAX(at),1,10) FROM inference_budget_events e
                     WHERE e.request_id=b.request_id AND e.action='charge_reconciled'),'') day,
           1 requests, r.status IS 'pending' pending, r.status IS NULL missing,
           b.estimated_usd IS NULL unknown_estimates, b.review_required reviews,
           MAX(0,b.held_micro)/1000000 held_units, MAX(0,b.held_micro)%1000000 held_fraction,
           MAX(0,COALESCE(b.charge_micro,0))/1000000 charged_units,
           MAX(0,COALESCE(b.charge_micro,0))%1000000 charged_fraction,
           (typeof(b.held_micro)!='integer' OR b.held_micro<0 OR
             (b.charge_micro IS NOT NULL AND (typeof(b.charge_micro)!='integer' OR
               b.charge_micro<0 OR b.held_micro!=0))) invalid
    FROM inference_budget_reservations b
    LEFT JOIN inference_requests r ON r.id=b.request_id
"""
_FIELDS = (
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
_FIELDS_SQL = ", ".join(_FIELDS)
_TABLES = {
    "inference_budget_reservations": "request_id",
    "inference_requests": "id",
    "inference_budget_events": "request_id",
}


def _triggers():
    """Capture the preimage. Apply both deltas only if the write actually ran.

    In particular, INSERT OR IGNORE may fire BEFORE without an AFTER. The next
    write replaces the scratch rows. They contain only numerical contributions
    and budget/day keys, never request bodies or billing references.
    """
    subtract = ", ".join(f"{f}=inference_budget_days.{f}-prior.{f}" for f in _FIELDS)
    totals = ", ".join(f"SUM({f}) AS {f}" for f in _FIELDS)
    add = ", ".join(f"{f}={f}+excluded.{f}" for f in _FIELDS)
    for table, key in _TABLES.items():
        for op, refs in (("INSERT", ["NEW"]), ("UPDATE", ["OLD", "NEW"]), ("DELETE", ["OLD"])):
            keys = ",".join(f"{ref}.{key}" for ref in refs)
            guard = ""
            if table == "inference_budget_events":
                guard = "WHEN " + " OR ".join(f"{ref}.action='charge_reconciled'" for ref in refs)
            current = f"""SELECT budget,day,{_FIELDS_SQL} FROM inference_receipt_values
                           WHERE request_id IN ({keys})"""
            name = f"daily_{table}_{op.lower()}"
            yield (
                name + "_before",
                f"""BEFORE {op} ON {table} {guard} BEGIN
                DELETE FROM inference_previous_values;
                INSERT INTO inference_previous_values {current};
            END""",
            )
            yield (
                name + "_after",
                f"""AFTER {op} ON {table} {guard} BEGIN
                UPDATE inference_budget_days SET {subtract}
                    FROM (SELECT budget,day,{totals} FROM inference_previous_values
                          GROUP BY budget,day) prior
                    WHERE inference_budget_days.budget=prior.budget
                      AND inference_budget_days.day=prior.day;
                INSERT INTO inference_budget_days {current}
                    ON CONFLICT(budget,day) DO UPDATE SET {add};
                DELETE FROM inference_previous_values;
            END""",
            )


_TRIGGERS = dict(_triggers())
_OBJECTS = {
    "inference_receipt_values",
    "inference_budget_days",
    "inference_previous_values",
    "inference_charge_by_request",
    *_TRIGGERS,
}
_CHECK = (
    "SELECT COUNT(*) FROM sqlite_master WHERE name IN (" + ",".join("?" for _ in _OBJECTS) + ")"
)


def ready(db):
    # Offline readers and operators opening a pre-index backup use raw receipts.
    if db.execute(_CHECK, tuple(_OBJECTS)).fetchone()[0] != len(_OBJECTS):
        return False
    # A truncated index must never create new headroom. COUNT(*) on the
    # complete table uses SQLite's b-tree count, with no per-receipt joins.
    return bool(
        db.execute("""
        SELECT (SELECT count(*) FROM inference_budget_reservations) =
               (SELECT COALESCE(sum(requests),0) FROM inference_budget_days)
    """).fetchone()[0]
    )


def install(db):
    """Build once, atomically. A partial or interrupted installation is never used."""
    if not ready(db):
        begin_write(db)


def begin_write(db):
    """Check once per writer transaction, including a packed settlement.

    Raw reads tolerate missing buckets, but applying deltas to a partial index
    could double-count a hold or underflow on a later correction. Restore it
    from the receipts before any mutation and roll back with the caller.
    """
    db.execute("BEGIN IMMEDIATE")
    if ready(db):
        return
    for name in _TRIGGERS:
        db.execute(f"DROP TRIGGER IF EXISTS {name}")
    db.execute("DROP VIEW IF EXISTS inference_receipt_values")
    db.execute("DROP TABLE IF EXISTS inference_budget_days")
    db.execute("DROP TABLE IF EXISTS inference_previous_values")
    db.execute("""CREATE INDEX IF NOT EXISTS inference_charge_by_request
                  ON inference_budget_events(request_id, at) WHERE action='charge_reconciled'""")
    db.execute("CREATE VIEW inference_receipt_values AS " + _VIEW)
    columns = ", ".join(
        f"{f} INTEGER NOT NULL CHECK(typeof({f})='integer' AND {f}>=0)" for f in _FIELDS
    )
    db.execute(f"""CREATE TABLE inference_budget_days (
         budget TEXT NOT NULL, day TEXT NOT NULL, {columns},
         PRIMARY KEY(budget,day)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE inference_previous_values AS
                  SELECT * FROM inference_budget_days WHERE false""")
    totals = ", ".join(f"SUM({f})" for f in _FIELDS)
    db.execute(f"""INSERT INTO inference_budget_days
                   SELECT budget,day,{totals} FROM inference_receipt_values
                   GROUP BY budget,day""")
    for name, sql in _TRIGGERS.items():
        db.execute(f"CREATE TRIGGER {name} {sql}")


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
