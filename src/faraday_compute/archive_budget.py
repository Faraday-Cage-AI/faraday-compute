"""Model archive reservations. Keep provider I/O and run JSON off the inference path."""

from decimal import Decimal

from .store import Conflict

GIB = 1 << 30


def ceiling(profile, method):
    """One potential serving archive per original SageMaker policy training job."""
    aws = profile.compute.aws
    if not aws or method == "reward":
        return 0
    return (
        aws.max_artifact_bytes if aws.use_training_archive else min(aws.max_artifact_bytes, 5 * GIB)
    )


def price(size, rate):
    """One month, rounded up once per limit. Rates support eight decimal places."""
    if not rate:
        return 0
    hundredths_of_microdollar = int(Decimal(rate) * 100_000_000)
    return (size * hundredths_of_microdollar + GIB * 100 - 1) // (GIB * 100)


def record(db, identifier, project, size, verified=False):
    db.execute(
        """INSERT INTO managed_archive_holds(run_id,project,bytes,verified)
           VALUES(?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET
           project=excluded.project, bytes=excluded.bytes, verified=excluded.verified""",
        (identifier, project, size, verified),
    )


def refresh(db, journal, run, *, terminal):
    """Never release an uncertain upload on the basis of a failed/stopped job."""
    from .managed_serving import serving_archive_receipt

    if "serving_from" in run:
        return
    try:
        profile = journal.saved_profile(db, run)
        size = ceiling(profile, run["request"]["recipe"]["method"])
    except (ValueError, TypeError, KeyError):
        # A damaged historical profile must never block stopping the GPU.
        # Preserve any existing hold and let the missing-row check fail closed
        # for legacy jobs whose original ceiling cannot be reconstructed.
        return
    verified = False
    if size:
        aws = profile.compute.aws
        try:
            receipt = serving_archive_receipt(journal, db, run, aws, aws)
        except (ValueError, KeyError, TypeError):
            # An untrusted or missing receipt cannot lower the ceiling. Only
            # release a terminal run whose upload could never have started.
            if terminal:
                name = "training/Job" if aws.use_training_archive else "candidate/Archive"
                attempted = run["result"].get("candidate_operations") or (
                    aws.use_training_archive and run["result"].get("training_archive")
                )
                if (
                    not attempted
                    and not db.execute(
                        "SELECT 1 FROM managed_operations WHERE run_id=? AND name=?",
                        (run["id"], name),
                    ).fetchone()
                ):
                    size = 0
        else:
            size = receipt["bytes"]
            verified = True
    record(db, run["id"], profile.project, size, verified)


def backfill(db, journal, terminal):
    """Import old journals under the same lock as admissions. Skip serving aliases."""
    missing = """
        SELECT r.id FROM managed_runs r
        JOIN managed_compute_holds h ON h.run_id=r.id AND h.stage='training'
        LEFT JOIN managed_archive_holds a ON a.run_id=r.id
        WHERE r.tenant=? AND a.run_id IS NULL
    """
    params = (journal.tenant,)
    if not db.execute(missing, params).fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    for (identifier,) in db.execute(missing, params).fetchall():
        try:
            run = journal.get(identifier, db)
            refresh(db, journal, run, terminal=run["phase"] in terminal)
        except (ValueError, KeyError, TypeError):
            # Keep historical damage from preventing operator recovery. The
            # missing row blocks pricing until the journal is repaired.
            continue


def totals(db):
    """Return aggregate bytes without exposing run IDs, paths, prompts or source names."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='managed_runs'").fetchone():
        return {}, 0, 0, 0, 0
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='managed_archive_holds'").fetchone():
        raise Conflict("Initialize the managed journal before pricing archives")
    if db.execute(
        """SELECT 1 FROM managed_compute_holds h LEFT JOIN managed_archive_holds a
           ON h.run_id=a.run_id WHERE h.stage='training' AND a.run_id IS NULL LIMIT 1"""
    ).fetchone():
        raise Conflict(
            "Incomplete archive accounting. Ask the operator to check the managed journal."
        )
    projects = {}
    pending = published = awaiting = verified = 0
    for project, size, status, count in db.execute(
        """SELECT project, SUM(bytes), verified, COUNT(*) FROM managed_archive_holds
           WHERE bytes>0 GROUP BY project, verified"""
    ):
        projects[project] = projects.get(project, 0) + size
        if status:
            published += size
            verified += count
        else:
            pending += size
            awaiting += count
    return projects, published, pending, verified, awaiting
