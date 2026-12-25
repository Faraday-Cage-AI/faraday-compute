-- Durable job claims. A worker owns a job only while it holds a live lease, and
-- every claim bumps `generation`. Results are committed against the generation
-- that was claimed, so a worker that was presumed dead cannot commit after its
-- job was handed to another worker. All times come from the database clock.
CREATE TABLE jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind <> ''),
    dedupe_key TEXT UNIQUE,
    payload JSONB NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(payload) = 'object'),
    state TEXT NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'canceled')),
    -- Incremented by every claim. Zero means never claimed.
    generation BIGINT NOT NULL DEFAULT 0 CHECK (generation >= 0),
    -- Claims that were not given back by a drain. A job fails when it is
    -- claimed again after max_attempts.
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    run_after TIMESTAMPTZ NOT NULL DEFAULT now(),
    claimed_by TEXT,
    lease_expires_at TIMESTAMPTZ,
    cancel_requested_at TIMESTAMPTZ,
    result JSONB,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    CHECK ((state = 'running') = (claimed_by IS NOT NULL AND lease_expires_at IS NOT NULL)),
    CHECK ((state IN ('succeeded', 'failed', 'canceled')) = (finished_at IS NOT NULL)),
    CHECK (result IS NULL OR state = 'succeeded'),
    CHECK (attempts <= max_attempts)
);
CREATE INDEX jobs_queued ON jobs (run_after) WHERE state = 'queued';
CREATE INDEX jobs_leases ON jobs (lease_expires_at) WHERE state = 'running';

-- A finished job never changes again, whatever code or operator touches it.
CREATE FUNCTION jobs_finished_is_final() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    IF OLD.state IN ('succeeded', 'failed', 'canceled') THEN
        RAISE EXCEPTION 'job % is already %', OLD.id, OLD.state
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER jobs_finished_is_final BEFORE UPDATE ON jobs
    FOR EACH ROW EXECUTE FUNCTION jobs_finished_is_final();
