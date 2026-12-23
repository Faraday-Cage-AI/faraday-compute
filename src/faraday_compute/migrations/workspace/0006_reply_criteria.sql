-- Optional blind ratings share the decision's lifetime and trace revocation rules.
-- A null value preserves earlier decisions and reviews without a checklist.
ALTER TABLE environment_reply_reviews ADD COLUMN criteria JSONB
    CHECK (criteria IS NULL OR (decision IS NOT NULL AND jsonb_typeof(criteria) = 'object'));
ALTER TABLE prompt_reply_reviews ADD COLUMN criteria JSONB
    CHECK (criteria IS NULL OR (decision IS NOT NULL AND jsonb_typeof(criteria) = 'object'));
