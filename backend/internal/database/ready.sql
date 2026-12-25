WITH live(schema_name) AS (
    SELECT 'home' UNION SELECT replace(id, '-', '_') FROM control.workspaces
), required(hook, handler, reviews) AS (
    VALUES
      ('remove_ineligible_reply_reviews', 'remove_reply_reviews',
       'environment_reply_reviews'),
      ('remove_ineligible_prompt_reviews', 'remove_prompt_reviews',
       'prompt_reply_reviews')
)
SELECT NOT EXISTS (
    SELECT FROM live l CROSS JOIN required r
    WHERE NOT EXISTS (
        SELECT FROM pg_namespace n
        JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = 'traces'
        JOIN pg_trigger t ON t.tgrelid = c.oid
        JOIN pg_proc f ON f.oid = t.tgfoid AND f.pronamespace = n.oid
        JOIN pg_class v ON v.relnamespace = n.oid AND v.relname = r.reviews
        WHERE n.nspname = l.schema_name AND t.tgname = r.hook AND f.proname = r.handler
          AND t.tgenabled IN ('O', 'A') AND t.tgtype = 17  -- AFTER UPDATE FOR EACH ROW
          AND ('search_path=' || n.nspname || ', pg_catalog') = ANY(f.proconfig)
          AND has_table_privilege(v.oid, 'SELECT') AND has_table_privilege(v.oid, 'DELETE')
          AND EXISTS (
              SELECT FROM pg_attribute a WHERE a.attrelid = v.oid
                AND a.attname = 'criteria' AND a.atttypid = 'jsonb'::regtype
                AND NOT a.attisdropped
          )
          AND (cardinality(t.tgattr) = 0 OR 2 = (
              SELECT count(*) FROM pg_attribute a
              WHERE a.attrelid = c.oid AND a.attnum = ANY(t.tgattr)
                AND a.attname IN ('status', 'redactions')
          ))
    )
)
AND (SELECT max(version) FROM control.schema_migrations) = '0004_checkpoint_shares'
AND NOT EXISTS (
    SELECT FROM live
    LEFT JOIN control.workspace_schema_versions USING (schema_name)
    GROUP BY schema_name
    HAVING NOT (array_agg(version) @> ARRAY[
        '0001_initial', '0002_main_ledgers', '0003_rollouts',
        '0004_reply_reviews', '0005_prompt_comparisons', '0006_reply_criteria',
        '0007_job_claims', '0008_compute_operations',
        '0009_managed_orchestration', '0010_checkpoint_promotion', '0011_recorded_measurements'
    ])
)
