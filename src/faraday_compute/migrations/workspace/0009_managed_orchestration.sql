-- Managed training orchestrated by the Go operator. One row per run, written in
-- the same transaction as its budget hold and the job that drives it, so a
-- run exists if and only if its money is held and somebody will work on it.
-- Money stays in managed_compute_holds and managed_events (the tables both
-- operators' budgets already read); provider resources stay in
-- compute_operations. This table holds what neither of those knows: the sealed
-- plan, where the run is, and the stop request.
-- All times come from the database clock.
CREATE TABLE run_orders (
    id TEXT PRIMARY KEY CHECK (id ~ '^[0-9a-f]{32}$'),
    -- The caller's idempotency key. Submitting the same key and plan again
    -- returns this run and holds nothing more.
    request_key TEXT NOT NULL UNIQUE CHECK (request_key <> ''),
    -- sha256 of the canonical plan. The plan never changes after admission.
    plan_digest TEXT NOT NULL CHECK (plan_digest ~ '^[0-9a-f]{64}$'),
    plan JSONB NOT NULL CHECK (jsonb_typeof(plan) = 'object'),
    project TEXT NOT NULL CHECK (project <> ''),
    -- The phases of managed_store.TRANSITIONS that a training-only run uses.
    phase TEXT NOT NULL DEFAULT 'queued'
        CHECK (phase IN ('queued', 'staging', 'training', 'verifying', 'stopping',
                         'attention', 'stopped', 'failed', 'artifact_ready')),
    -- Every change adds one. A transition only applies to the revision it read.
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision >= 1),
    -- The end of training, fixed at admission. A retry never recalculates it,
    -- because the provider contract carries it.
    deadline TIMESTAMPTZ NOT NULL,
    stop_requested_at TIMESTAMPTZ,
    -- What the run is stopping for, and the phase it ends in when it is over
    -- ('failed' or 'stopped').
    stop_reason TEXT,
    stop_final TEXT CHECK (stop_final IN ('failed', 'stopped')),
    progress JSONB CHECK (progress IS NULL OR jsonb_typeof(progress) = 'object'),
    result JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(result) = 'object'),
    -- Which generation of the drive job works on this run. Starting a new one
    -- (see Resume) takes the next number, because a finished job's dedupe key
    -- can never be queued again.
    drive_epoch INTEGER NOT NULL DEFAULT 0 CHECK (drive_epoch >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    CHECK ((phase IN ('stopped', 'failed', 'artifact_ready')) = (finished_at IS NOT NULL)),
    CHECK (phase NOT IN ('stopping', 'attention') OR stop_final IS NOT NULL)
);
CREATE INDEX run_orders_open ON run_orders (created_at)
    WHERE phase NOT IN ('stopped', 'failed', 'artifact_ready');

-- A finished run never changes again, whatever code or operator touches it.
CREATE FUNCTION run_orders_finished_is_final() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    IF OLD.phase IN ('stopped', 'failed', 'artifact_ready') THEN
        RAISE EXCEPTION 'run % is already %', OLD.id, OLD.phase
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER run_orders_finished_is_final BEFORE UPDATE ON run_orders
    FOR EACH ROW EXECUTE FUNCTION run_orders_finished_is_final();

-- The verified checkpoint a run published. One per run, written in the
-- transaction that finishes the run.
CREATE TABLE run_checkpoints (
    run_id TEXT PRIMARY KEY REFERENCES run_orders (id),
    -- The training receipt's own digest: the identity of the checkpoint.
    artifact_sha256 TEXT NOT NULL CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    adapter_sha256 TEXT NOT NULL CHECK (adapter_sha256 ~ '^[0-9a-f]{64}$'),
    kind TEXT NOT NULL CHECK (kind <> ''),
    -- Every file with its digest and size, as verified when it was registered.
    files JSONB NOT NULL CHECK (jsonb_typeof(files) = 'object'),
    registered_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- A checkpoint never changes once registered.
CREATE FUNCTION run_checkpoints_are_final() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION 'checkpoint of run % cannot be changed', OLD.run_id
        USING ERRCODE = 'integrity_constraint_violation';
END
$$;
CREATE TRIGGER run_checkpoints_are_final BEFORE UPDATE OR DELETE ON run_checkpoints
    FOR EACH ROW EXECUTE FUNCTION run_checkpoints_are_final();
