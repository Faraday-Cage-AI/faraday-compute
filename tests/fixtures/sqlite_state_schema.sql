-- SQLite state schema as created by the last SQLite release, for import tests.
CREATE TABLE active_capabilities (
                    name TEXT PRIMARY KEY, capability_id TEXT NOT NULL
                );
CREATE TABLE capabilities (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL,
                    status TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(name, version)
                );
CREATE TABLE cluster_profiles (id TEXT PRIMARY KEY, tenant TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE comparison_trace_sources (request_id TEXT PRIMARY KEY, body TEXT NOT NULL, digest TEXT NOT NULL);
CREATE TABLE corrections (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE decision_records (id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE environment_benchmarks (id TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE environment_dataset_runs (run_id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL, environment_id TEXT NOT NULL);
CREATE TABLE environment_runs (id TEXT PRIMARY KEY, state TEXT NOT NULL, owner TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, plan_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
                );
CREATE TABLE improvement_final_tests (
                    tenant TEXT NOT NULL, source_id TEXT PRIMARY KEY, test_sha256 TEXT NOT NULL,
                    run_id TEXT NOT NULL UNIQUE, test_id TEXT NOT NULL, actor TEXT NOT NULL,
                    started TEXT NOT NULL, body TEXT NOT NULL, UNIQUE (tenant, test_sha256)
                );
CREATE TABLE inference_alias_events (
                    name TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(name, revision)
                );
CREATE TABLE inference_aliases (
                    name TEXT PRIMARY KEY, body TEXT NOT NULL
                );
CREATE TABLE inference_answer_checks (
                    endpoint TEXT PRIMARY KEY, body TEXT NOT NULL
                );
CREATE TABLE inference_budget_bindings (
                    endpoint TEXT PRIMARY KEY, budget TEXT NOT NULL
                );
CREATE TABLE inference_budget_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, budget TEXT NOT NULL,
                    request_id TEXT, at TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
                );
CREATE TABLE inference_budget_reservations (
                    request_id TEXT PRIMARY KEY, budget TEXT NOT NULL,
                    reserved_micro INTEGER NOT NULL, held_micro INTEGER NOT NULL,
                    charge_micro INTEGER, estimated_usd TEXT,
                    review_required INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 0
                );
CREATE TABLE inference_budgets (
                    name TEXT PRIMARY KEY, enabled INTEGER NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE inference_credential_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, credential_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL
                );
CREATE TABLE inference_credential_requests (
                    request_id TEXT PRIMARY KEY, credential_id TEXT NOT NULL
                );
CREATE TABLE inference_credentials (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, body TEXT NOT NULL,
                    digest TEXT NOT NULL, token_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                    created_by TEXT NOT NULL, revoked_at TEXT, revoked_by TEXT,
                    last_used_at TEXT, window TEXT NOT NULL DEFAULT '',
                    window_used INTEGER NOT NULL DEFAULT 0
                );
CREATE TABLE inference_endpoints (
                    name TEXT PRIMARY KEY, enabled INTEGER NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE inference_requests (
                    id TEXT PRIMARY KEY, endpoint TEXT NOT NULL,
                    status TEXT NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE inference_setup_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, setup_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
CREATE TABLE inference_setup_receipts (
                    setup_id TEXT PRIMARY KEY, body TEXT NOT NULL
                );
CREATE TABLE inference_setups (
                    id TEXT PRIMARY KEY, tenant TEXT NOT NULL,
                    create_digest TEXT NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE learning_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, resource_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
                );
CREATE TABLE learning_owner (tenant TEXT PRIMARY KEY);
CREATE TABLE learning_reports (
                    id TEXT PRIMARY KEY, capability_id TEXT NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE load_requests (
                    run_id TEXT NOT NULL, sequence INTEGER NOT NULL,
                    settled INTEGER NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY(run_id, sequence)
                );
CREATE TABLE load_runs (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE managed_compute_holds (
                    run_id TEXT NOT NULL, stage TEXT NOT NULL,
                    reserved_micro INTEGER NOT NULL, held_micro INTEGER NOT NULL,
                    charge_micro INTEGER, revision INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(run_id,stage)
                );
CREATE TABLE managed_draft_runs (
                    run_id TEXT PRIMARY KEY, draft_id TEXT NOT NULL,
                    draft_digest TEXT NOT NULL, draft_revision INTEGER NOT NULL
                );
CREATE TABLE managed_endpoints (
                    endpoint TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE
                );
CREATE TABLE managed_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
CREATE TABLE managed_operations (
                    run_id TEXT NOT NULL, name TEXT NOT NULL,
                    body TEXT NOT NULL, PRIMARY KEY(run_id,name)
                );
CREATE TABLE managed_profiles (
                    name TEXT PRIMARY KEY, tenant TEXT NOT NULL,
                    digest TEXT NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE managed_runs (
                    id TEXT PRIMARY KEY, tenant TEXT NOT NULL, profile TEXT NOT NULL,
                    create_digest TEXT NOT NULL, phase TEXT NOT NULL,
                    revision INTEGER NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE plans (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE reports (
                    plan_id TEXT PRIMARY KEY, body TEXT NOT NULL
                );
CREATE TABLE trace_contexts (
            record_id TEXT PRIMARY KEY, project TEXT NOT NULL, evidence_kind TEXT NOT NULL,
            trace_id TEXT NOT NULL, span_id TEXT NOT NULL, parent_span_id TEXT,
            UNIQUE(project,evidence_kind,trace_id,span_id)
        );
CREATE TABLE trace_credential_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, credential_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL
                );
CREATE TABLE trace_credential_owner (tenant TEXT PRIMARY KEY);
CREATE TABLE trace_credentials (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, spec TEXT NOT NULL,
                    digest TEXT NOT NULL, token_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                    created_by TEXT NOT NULL, revoked_at TEXT, revoked_by TEXT,
                    used INTEGER NOT NULL DEFAULT 0, last_used_at TEXT,
                    window TEXT NOT NULL DEFAULT '', window_used INTEGER NOT NULL DEFAULT 0
                );
CREATE TABLE trace_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, trace_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
CREATE TABLE trace_exports (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL,
                    digest TEXT NOT NULL, trace_ids TEXT NOT NULL
                );
CREATE TABLE trace_outcomes (
                    id TEXT PRIMARY KEY, trace_record_id TEXT NOT NULL,
                    trace_digest TEXT NOT NULL, digest TEXT NOT NULL,
                    created_at TEXT NOT NULL, actor TEXT NOT NULL,
                    body TEXT, redactions INTEGER NOT NULL,
                    supersedes TEXT UNIQUE
                );
CREATE TABLE trace_owner (tenant TEXT PRIMARY KEY);
CREATE TABLE trace_retention_state (
                    id INTEGER PRIMARY KEY CHECK(id=1), checked_at TEXT NOT NULL,
                    removed INTEGER NOT NULL, actor TEXT NOT NULL
                );
CREATE TABLE traces (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, trace_id TEXT NOT NULL,
                    digest TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL, body TEXT NOT NULL, review TEXT,
                    redactions INTEGER NOT NULL, UNIQUE(project, trace_id)
                );
CREATE TABLE training_draft_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, draft_id TEXT NOT NULL,
                    at TEXT NOT NULL, action TEXT NOT NULL,
                    actor TEXT NOT NULL, detail TEXT NOT NULL
                );
CREATE TABLE training_draft_plans (
                    draft_id TEXT NOT NULL, draft_digest TEXT NOT NULL,
                    setup_digest TEXT NOT NULL, plan_id TEXT NOT NULL UNIQUE,
                    PRIMARY KEY (draft_id, draft_digest)
                );
CREATE TABLE training_drafts (
                    id TEXT PRIMARY KEY, tenant TEXT NOT NULL,
                    create_digest TEXT NOT NULL, body TEXT NOT NULL
                );
CREATE TABLE training_records (
                id TEXT PRIMARY KEY, tenant TEXT NOT NULL,
                digest TEXT NOT NULL, body TEXT NOT NULL
            );
CREATE TABLE workflow_cost_plans (run_id TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY (run_id,revision));
CREATE TABLE workflow_evaluation_policies (id TEXT PRIMARY KEY, environment_id TEXT NOT NULL, body TEXT NOT NULL, run_id TEXT UNIQUE);
CREATE TABLE workspace_events (
                    seq INTEGER PRIMARY KEY, at TEXT, space TEXT, actor TEXT,
                    action TEXT, subject TEXT, role TEXT
                );
CREATE TABLE workspace_members (
                    realm TEXT NOT NULL, space TEXT NOT NULL, email TEXT NOT NULL,
                    id TEXT NOT NULL UNIQUE, role TEXT NOT NULL, status TEXT NOT NULL,
                    expires INTEGER, configured INTEGER NOT NULL,
                    PRIMARY KEY (realm, space, email)
                );
CREATE TABLE workspaces (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, normalized TEXT NOT NULL UNIQUE
                );
CREATE INDEX environment_run_state ON environment_runs(state);
CREATE INDEX inference_budget_requests
                    ON inference_budget_reservations(budget);
CREATE INDEX inference_credential_usage
                    ON inference_credential_requests(credential_id);
CREATE INDEX inference_endpoint_requests
                    ON inference_requests(endpoint, status);
CREATE INDEX inference_identity
                    ON inference_credentials(token_hash);
CREATE INDEX inference_recent_requests
                    ON inference_requests(endpoint);
CREATE INDEX managed_draft_runs_by_draft
                    ON managed_draft_runs(draft_id);
CREATE INDEX trace_context_lookup
            ON trace_contexts(project,evidence_kind,trace_id);
CREATE INDEX trace_event_lookup ON trace_events(trace_id, action);
CREATE INDEX trace_outcome_parent ON trace_outcomes(trace_record_id);
CREATE INDEX traces_expiry ON traces(expires_at);
CREATE INDEX traces_request_identity ON traces(trace_id);
CREATE TABLE billing_accounts (
                    space TEXT PRIMARY KEY, realm TEXT NOT NULL, reference TEXT UNIQUE NOT NULL,
                    started INTEGER NOT NULL, customer TEXT UNIQUE
                );
CREATE TABLE billing_contacts (
                    realm TEXT NOT NULL, space TEXT NOT NULL, member TEXT,
                    revision INTEGER NOT NULL, PRIMARY KEY (realm,space)
                );
CREATE TABLE budget_emails (
                    realm TEXT NOT NULL, space TEXT NOT NULL, member TEXT NOT NULL,
                    enabled INTEGER NOT NULL, revision INTEGER NOT NULL, period TEXT,
                    notified TEXT NOT NULL DEFAULT '{}', attempt TEXT, attempted_at TEXT,
                    status TEXT, retry_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (realm, space, member)
                );
CREATE TABLE billing_event_receipts (
                    event_digest TEXT PRIMARY KEY, reference TEXT NOT NULL
                );
CREATE TABLE download_authorizations (
                    tenant TEXT NOT NULL, kind TEXT NOT NULL, artifact_id TEXT NOT NULL,
                    filename TEXT NOT NULL, actor TEXT NOT NULL, authorized_at TEXT NOT NULL
                );
CREATE TABLE environment_regrades (run_id TEXT NOT NULL, digest TEXT NOT NULL, created_at TEXT NOT NULL, body TEXT NOT NULL, sources TEXT NOT NULL, PRIMARY KEY(run_id,digest));
CREATE TABLE managed_archive_holds (
                    run_id TEXT PRIMARY KEY, project TEXT NOT NULL,
                    bytes INTEGER NOT NULL
                        CHECK(typeof(bytes)='integer' AND bytes BETWEEN 0 AND 68719476736),
                    verified INTEGER NOT NULL CHECK(verified IN (0,1))
                );
CREATE TABLE withdrawn_uploads (
                    tenant TEXT NOT NULL, snapshot_id TEXT NOT NULL, dataset_id TEXT NOT NULL,
                    actor TEXT NOT NULL, withdrawn_at TEXT NOT NULL,
                    PRIMARY KEY(tenant, snapshot_id)
                );
CREATE TABLE workspace_budget_versions (
                    revision INTEGER PRIMARY KEY AUTOINCREMENT,
                    changed_at TEXT NOT NULL, actor TEXT NOT NULL,
                    period_start TEXT NOT NULL, reset_day INTEGER NOT NULL,
                    policy TEXT NOT NULL
                );
CREATE INDEX billing_receipts_by_reference
                    ON billing_event_receipts(reference);
CREATE INDEX download_source
                    ON download_authorizations(tenant, kind, artifact_id);
