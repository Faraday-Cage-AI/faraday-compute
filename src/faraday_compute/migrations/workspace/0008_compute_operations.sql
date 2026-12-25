-- Provider operation journal. One row per provider resource a run asked for
-- (a Kubernetes Job, a SageMaker training job, a local worker). The row is
-- written before the provider is called, so a crash or a lost reply can never
-- turn into a second allocation: `dispatched` stays true until the provider
-- definitively refused the create, and a dispatched resource that cannot be
-- found is treated as possibly running until its cleanup deadline passes.
-- All times come from the database clock.
CREATE TABLE compute_operations (
    run_id TEXT NOT NULL CHECK (run_id <> ''),
    name TEXT NOT NULL CHECK (name <> ''),
    seq BIGINT GENERATED ALWAYS AS IDENTITY,
    target TEXT NOT NULL CHECK (target IN ('local', 'kubernetes', 'sagemaker')),
    role TEXT NOT NULL CHECK (role IN ('training', 'candidate')),
    kind TEXT NOT NULL CHECK (kind <> ''),
    -- sha256 of the canonical contract. A retry with a different contract is refused.
    digest TEXT NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    contract JSONB NOT NULL CHECK (jsonb_typeof(contract) = 'object'),
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'dispatching', 'rejected', 'observed', 'removing', 'removed')),
    -- True once a create may have reached the provider and nobody has seen it
    -- refused. Never cleared by a lost reply.
    dispatched BOOLEAN NOT NULL DEFAULT false,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    -- A rejected create may be tried again after this. Null with state
    -- 'rejected' means retrying cannot help.
    retry_at TIMESTAMPTZ,
    receipt JSONB CHECK (receipt IS NULL OR jsonb_typeof(receipt) = 'object'),
    deadline TIMESTAMPTZ NOT NULL,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    removed_at TIMESTAMPTZ,
    -- Kubernetes scopes names by kind, so a ConfigMap, a NetworkPolicy and a Job
    -- of one run share a name.
    PRIMARY KEY (run_id, kind, name),
    CHECK (state <> 'observed' OR receipt IS NOT NULL),
    CHECK ((state = 'removed') = (removed_at IS NOT NULL)),
    CHECK (NOT (state = 'pending' AND dispatched))
);
CREATE UNIQUE INDEX compute_operations_seq ON compute_operations (seq);
CREATE INDEX compute_operations_open ON compute_operations (run_id, seq) WHERE state <> 'removed';

-- A removed operation never changes again, whatever code or operator touches it.
CREATE FUNCTION compute_operations_removed_is_final() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    IF OLD.state = 'removed' THEN
        RAISE EXCEPTION 'compute operation %/% is already removed', OLD.run_id, OLD.name
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER compute_operations_removed_is_final BEFORE UPDATE ON compute_operations
    FOR EACH ROW EXECUTE FUNCTION compute_operations_removed_is_final();

-- A run that was told to shut down. Begin refuses new operations for it in the
-- same transaction that reads this table, so a queued provision job cannot
-- allocate after shutdown finished, and a later contract of the same run
-- cannot start after shutdown began.
CREATE TABLE compute_run_stops (
    run_id TEXT PRIMARY KEY CHECK (run_id <> ''),
    stopped_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
