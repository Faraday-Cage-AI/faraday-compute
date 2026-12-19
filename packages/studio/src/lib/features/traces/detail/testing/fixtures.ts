import type { Harness } from "#lib/test/studio-harness.ts";
import type {
    TraceDetail,
    TraceEnvironmentPlan,
    TraceImpact,
    TraceLinkItem,
    TraceOutcome,
} from "../types.ts";

export const digest = "d".repeat(64);
export const outcomesDigest = "o".repeat(64);

export const policy = {
    tenant: "synthetic",
    project: "workflow-review",
    principals: ["operator@example.com"],
    approved_by: "operator@example.com",
    rights_ref: "agreement-7",
    allowed_uses: ["training", "evaluation"],
};

/** A pending trace with request content that can be approved. */
export function trace(overrides: Partial<TraceDetail> = {}): TraceDetail {
    return {
        id: "trace-0001",
        trace_id: "7f0c1d2e-0000-4000-8000-000000000001",
        project: "workflow-review",
        status: "pending",
        digest,
        created_at: "2026-12-01T10:00:00+00:00",
        expires_at: "2026-12-08T10:00:00+00:00",
        redactions: 0,
        comparison: null,
        review: null,
        outcomes: { items: [], digest: outcomesDigest },
        export_ids: [],
        events: [{ action: "recorded", at: "2026-12-01T10:00:00+00:00" }],
        body: {
            workflow: "shipment-review",
            operation: "check-order",
            source_kind: "application",
            source_ref: "req-42",
            evidence_kind: "synthetic",
            outcome: "completed",
            code_revision: null,
            duration_ms: 120,
            context: null,
            consent: {
                fields: ["input", "output", "outcomes"],
                retention_days: 7,
                redaction_ref: "redaction-1",
                policy,
            },
            content: {
                input: "Is order SO-1042 ready to ship?",
                output: "Yes.",
                calls: [],
            },
        },
        ...overrides,
    };
}

export function outcome(overrides: Partial<TraceOutcome> = {}): TraceOutcome {
    return {
        id: "outcome-0001",
        actor: "operator@example.com",
        created_at: "2026-12-02T10:00:00+00:00",
        supersedes: null,
        redactions: 0,
        body: {
            signal: "shipment-approved",
            value: "success",
            basis: "system_record",
            observed_at: "2026-12-02T09:00:00+00:00",
            evidence_ref: "erp-event-9",
            note: null,
        },
        ...overrides,
    };
}

export function impact(overrides: Partial<TraceImpact> = {}): TraceImpact {
    return {
        trace_id: "trace-0001",
        trace_status: "approved",
        expires_at: "2026-12-12T10:00:00+00:00",
        managed_runs: [],
        decisions: [],
        exports: [],
        download_authorizations: [],
        source_usable: true,
        environments: [
            {
                id: "env-0001",
                name: "shipment-env",
                source_eligibility: {
                    state: "eligible",
                    usable: true,
                    reason: "",
                },
            },
        ],
        learning_drafts: [
            { id: "draft-0001", name: "shipment-draft", revision: 2 },
        ],
        job_plans: [
            {
                id: "plan-0001",
                name: "shipment-plan",
                status: "approved",
                requires_run_review: false,
            },
        ],
        export_ids: ["export-0001"],
        truncated: false,
        errors: [],
        boundary: "Withdrawal does not delete copies outside this workspace.",
        checked_at: "2026-12-03T10:00:00+00:00",
        ...overrides,
    };
}

export function step(
    id: string,
    parent: string | null,
    overrides: Partial<TraceLinkItem> = {},
): TraceLinkItem {
    return {
        id,
        span_id: id,
        parent_span_id: parent,
        workflow: "<script>canary</script>",
        source_ref: "<img>",
        source_kind: "code",
        outcome: "completed",
        status: "metadata_only",
        duration_ms: 1,
        ...overrides,
    };
}

export function environmentPlan(
    overrides: Partial<TraceEnvironmentPlan> = {},
): TraceEnvironmentPlan {
    return {
        selection: { name: "shipment-review-environment", trace_ids: ["a1"] },
        digest: "p".repeat(64),
        environment_id: "env-built",
        evidence_kind: "synthetic",
        ready: true,
        task_count: 12,
        counts: { train: 8, dev: 2, test: 2 },
        group_counts: { train: 4, dev: 1, test: 1 },
        blockers: [],
        policy,
        source_expires_at: "2026-12-08T10:00:00+00:00",
        tool_names: [],
        ...overrides,
    };
}

/** An approved trace in the inbox list, usable for an environment. */
export function approved(
    id: string,
    workflow = "shipment-review",
    overrides: Partial<TraceDetail> = {},
): TraceDetail {
    const base = trace();
    return trace({
        id,
        trace_id: `${id}-trace`,
        status: "approved",
        body: { ...base.body, workflow },
        ...overrides,
    });
}

/** The JSON body of the first call to `path` with `method`. */
export function sent(h: Harness, path: string, method = "POST"): unknown {
    const call = h.calls.find(
        (c) => c.path === path && (c.options.method ?? "GET") === method,
    );
    if (!call) throw new Error(`No ${method} ${path}`);
    return JSON.parse(String(call.options.body));
}

/** How often `path` was requested with `method`. */
export function count(h: Harness, path: string, method = "GET"): number {
    return h.calls.filter(
        (c) => c.path === path && (c.options.method ?? "GET") === method,
    ).length;
}
