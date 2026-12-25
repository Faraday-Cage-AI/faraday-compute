-- Evaluations of a published checkpoint, and the promotions they allow.
-- A checkpoint is registered in run_checkpoints in state requires_evaluation.
-- It is promoted, and so may be served, shared or given a model name, only on
-- the strength of a passing evaluation of that exact artifact. The rule is
-- kept here, not only in the Go operator, so that no code path, script or
-- operator can promote on a failed or missing evaluation.
-- All times come from the database clock.

-- A checkpoint is identified by its run and its artifact digest together.
ALTER TABLE run_checkpoints
    ADD CONSTRAINT run_checkpoints_identity UNIQUE (run_id, artifact_sha256);

-- One scored test of one checkpoint. Failed evaluations are kept: they are
-- evidence, and a newer failure keeps an older pass from being promoted.
CREATE TABLE checkpoint_evaluations (
    id TEXT PRIMARY KEY CHECK (id ~ '^[0-9a-f]{32}$'),
    -- Admission order. "Latest" is by this, never by score.
    seq BIGINT GENERATED ALWAYS AS IDENTITY,
    run_id TEXT NOT NULL,
    artifact_sha256 TEXT NOT NULL CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    -- The caller's idempotency key. The same key and report returns this row.
    request_key TEXT NOT NULL CHECK (request_key <> ''),
    -- The held-out file that was scored.
    test_sha256 TEXT NOT NULL CHECK (test_sha256 ~ '^[0-9a-f]{64}$'),
    metric TEXT NOT NULL CHECK (metric IN ('exact_match', 'contains', 'json_match')),
    total INTEGER NOT NULL CHECK (total >= 1),
    passed INTEGER NOT NULL CHECK (passed >= 0),
    errors INTEGER NOT NULL CHECK (errors >= 0),
    -- The bar the report was judged against, frozen before the test ran.
    min_score DOUBLE PRECISION NOT NULL CHECK (min_score >= 0 AND min_score <= 1),
    gate_passed BOOLEAN NOT NULL,
    report JSONB NOT NULL CHECK (jsonb_typeof(report) = 'object'),
    -- sha256 of the report as received.
    report_digest TEXT NOT NULL CHECK (report_digest ~ '^[0-9a-f]{64}$'),
    recorded_by TEXT NOT NULL CHECK (recorded_by <> ''),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (run_id, artifact_sha256) REFERENCES run_checkpoints (run_id, artifact_sha256),
    CHECK (passed + errors <= total),
    -- The stored verdict is the one the counts give. A row cannot say it
    -- passed with a score under its bar or with a failed case.
    CHECK (gate_passed = (passed::double precision / total >= min_score AND errors = 0)),
    UNIQUE (run_id, request_key),
    UNIQUE (seq),
    UNIQUE (id, run_id, artifact_sha256, gate_passed)
);
CREATE INDEX checkpoint_evaluations_latest ON checkpoint_evaluations (run_id, artifact_sha256, seq DESC);

-- A checkpoint that may be released. One per checkpoint.
CREATE TABLE checkpoint_promotions (
    run_id TEXT PRIMARY KEY,
    artifact_sha256 TEXT NOT NULL CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    evaluation_id TEXT NOT NULL,
    -- Always true. With the foreign key below it makes a failed evaluation
    -- impossible to cite: there is no checkpoint_evaluations row to match.
    gate_passed BOOLEAN NOT NULL DEFAULT true CHECK (gate_passed),
    promoted_by TEXT NOT NULL CHECK (promoted_by <> ''),
    promoted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (evaluation_id, run_id, artifact_sha256, gate_passed)
        REFERENCES checkpoint_evaluations (id, run_id, artifact_sha256, gate_passed)
);

-- Only the newest evaluation of a checkpoint can promote it. A later failure
-- of the same artifact means the earlier pass no longer stands.
CREATE FUNCTION checkpoint_promotions_need_latest() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    cited BIGINT;
BEGIN
    SELECT seq INTO cited FROM checkpoint_evaluations WHERE id = NEW.evaluation_id;
    IF EXISTS (
        SELECT FROM checkpoint_evaluations e
        WHERE e.run_id = NEW.run_id AND e.artifact_sha256 = NEW.artifact_sha256 AND e.seq > cited
    ) THEN
        RAISE EXCEPTION 'a newer evaluation of checkpoint % exists', NEW.run_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER checkpoint_promotions_need_latest BEFORE INSERT ON checkpoint_promotions
    FOR EACH ROW EXECUTE FUNCTION checkpoint_promotions_need_latest();

-- Evaluations and promotions are a record. Neither changes once written.
CREATE FUNCTION checkpoint_release_records_are_final() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION '% rows cannot be changed or removed', TG_TABLE_NAME
        USING ERRCODE = 'integrity_constraint_violation';
END
$$;
CREATE TRIGGER checkpoint_evaluations_are_final BEFORE UPDATE OR DELETE ON checkpoint_evaluations
    FOR EACH ROW EXECUTE FUNCTION checkpoint_release_records_are_final();
CREATE TRIGGER checkpoint_promotions_are_final BEFORE UPDATE OR DELETE ON checkpoint_promotions
    FOR EACH ROW EXECUTE FUNCTION checkpoint_release_records_are_final();
