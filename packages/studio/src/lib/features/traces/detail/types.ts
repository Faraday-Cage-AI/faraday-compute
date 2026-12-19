import type { SourceEligibility } from "#lib/features/plans/types.ts";

/** A recorded tool step: what was sent and what came back. */
export interface TraceToolCall {
    name: string;
    description?: string;
    arguments?: unknown;
    result?: unknown;
}

export interface TraceContent {
    input?: string | null;
    output?: string | null;
    calls?: TraceToolCall[] | null;
}

export interface TraceConsent {
    fields: string[];
    retention_days?: number;
    redaction_ref?: string;
    policy?: {
        tenant?: string;
        project?: string;
        principals?: string[];
        approved_by?: string;
        rights_ref?: string;
        allowed_uses?: string[];
        [key: string]: unknown;
    };
    [key: string]: unknown;
}

/** A later result reported for a trace. `supersedes` names the outcome it corrects. */
export interface TraceOutcome {
    id: string;
    actor?: string;
    created_at?: string;
    supersedes?: string | null;
    redactions?: number;
    body: {
        signal: string;
        value: string;
        basis: string;
        observed_at: string;
        evidence_ref: string;
        note?: string | null;
        [key: string]: unknown;
    };
}

/** Where a trace captured from a workflow comparison came from. */
export interface TraceComparison {
    state: string;
    split?: string;
    reason?: string;
    run_id?: string;
    [key: string]: unknown;
}

/** A trace as `GET /v1/traces/{id}` returns it. */
export interface TraceDetail {
    id: string;
    trace_id: string;
    project: string;
    status: string;
    digest: string;
    created_at?: string;
    expires_at?: string;
    redactions?: number;
    comparison?: TraceComparison | null;
    review?: {
        expected?: string | null;
        actor?: string;
        review_ref?: string;
        outcomes_digest?: string | null;
        [key: string]: unknown;
    } | null;
    outcomes?: { items: TraceOutcome[]; digest: string | null } | null;
    export_ids?: string[];
    events?: unknown[];
    body: {
        workflow: string;
        operation?: string | null;
        source_kind?: string;
        source_ref?: string;
        evidence_kind?: string;
        outcome?: string;
        code_revision?: string | null;
        duration_ms?: number | null;
        model?: string | null;
        context?: { trace_id: string; [key: string]: unknown } | null;
        consent?: TraceConsent | null;
        content?: TraceContent | null;
        [key: string]: unknown;
    };
    [key: string]: unknown;
}

/** What `GET /v1/traces/{id}/impact` lists: managed work that uses the trace. */
export interface TraceImpact {
    trace_id: string;
    expires_at: string;
    trace_status: string;
    decisions: { at: string; actor: string; action: string }[];
    exports: { id: string; created_by: string | null; created_at: string }[];
    managed_runs: {
        id: string;
        name: string;
        phase: string;
        requires_review: boolean;
        submitted_by: string | null;
        endpoint: string | null;
        endpoint_enabled: boolean;
        checkpoint_sha256: string | null;
    }[];
    download_authorizations: {
        id: string;
        kind: string;
        filename: string;
        actor: string;
        authorized_at: string;
    }[];
    source_usable: boolean;
    environments: {
        id: string;
        name: string;
        source_eligibility: SourceEligibility;
    }[];
    learning_drafts: { id: string; name: string; revision: number }[];
    job_plans: {
        id: string;
        name: string;
        status: string;
        requires_run_review?: boolean;
    }[];
    export_ids: string[];
    truncated?: boolean;
    errors: unknown[];
    boundary: string;
    checked_at: string;
}

/** One step of a linked request, as `GET /v1/traces/{id}/related` lists it. */
export interface TraceLinkItem {
    id: string;
    span_id: string;
    parent_span_id?: string | null;
    workflow: string;
    operation?: string | null;
    source_kind: string;
    source_ref: string;
    code_revision?: string | null;
    model?: string | null;
    duration_ms?: number | null;
    outcome?: string;
    status?: string;
}

export interface TraceRelated {
    anchor_id: string;
    project?: string;
    evidence_kind?: string;
    context: { trace_id: string } | null;
    items?: TraceLinkItem[];
    total?: number;
    limit?: number;
    truncated?: boolean;
    missing_parents?: string[];
    cycle_spans?: string[];
    errors?: unknown[];
}

/** What `POST /v1/traces/environment-plan` previews. */
export interface TraceEnvironmentPlan {
    selection: { name: string; trace_ids: string[]; [key: string]: unknown };
    digest: string;
    environment_id: string;
    evidence_kind: string;
    ready: boolean;
    task_count: number;
    counts: Record<"train" | "dev" | "test", number>;
    group_counts: Record<"train" | "dev" | "test", number>;
    blockers: string[];
    policy: {
        project: string;
        approved_by: string;
        rights_ref: string;
        principals: string[];
        [key: string]: unknown;
    };
    source_expires_at?: string | null;
    tool_names: string[];
    [key: string]: unknown;
}
