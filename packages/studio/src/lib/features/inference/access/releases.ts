export type Action = "shadow" | "advance" | "rollback";
export interface Criteria {
    min_samples: number;
    min_score: number;
    max_error_rate: number;
    max_p95_ms: number;
    max_service_p95_ms?: number;
}
export interface Evidence {
    endpoint: string;
    artifact_sha256: string;
    weights_sha256: string;
    dataset_sha256: string;
    benchmark_sha256: string;
    policy_sha256: string;
    deployment_sha256?: string;
    budget_digest: string;
    endpoint_digest: string;
    max_input_chars: number;
    max_output_tokens: number;
    lease_expires_at?: number;
    reserve_usd: string;
    metric: string;
    score: number;
    total: number;
}
export interface Stage {
    percent: 0 | 10 | 50 | 100;
    baseline: Evidence;
    candidate: Evidence;
    policy: Criteria;
}
export interface Metric {
    total: number;
    reviewed: number;
    correct: number;
    failures: number;
    pending: number;
    p95_ms: number | null;
    service_timed?: number;
    service_p50_ms?: number | null;
    service_p95_ms?: number | null;
}
export interface Attempt {
    id: string;
    actor: string;
    submitted_at: string;
    status: "checking" | "failed" | "applied";
    desired: Stage & { action: Action; reason: string; final: boolean };
    outcome: { revision?: number; reason?: string } | null;
}
export interface ApplicationAccess {
    checked: number;
    issues: {
        id: string;
        name: string | null;
        missing: "baseline" | "candidate" | "both" | "unverified";
    }[];
}

export function blocksAdvance(
    access: ApplicationAccess | null | undefined,
    percent: number,
) {
    // At 50% the next step sends every request to the candidate.
    return (
        access?.issues.some(
            (issue) => issue.missing !== "baseline" || percent < 50,
        ) ?? false
    );
}

export interface Release {
    checkpoint_rollouts?: boolean;
    application_access?: ApplicationAccess | null;
    monthly_blocker?: "workspace" | "project" | "unavailable" | null;
    shadow_check?: ShadowReceipt | null;
    recent_shadow_checks?: ShadowReceipt[];
    revision: number;
    digest: string;
    endpoint: string;
    enabled: boolean;
    observed: (Stage & { stage_id: string }) | null;
    attempts: Attempt[];
    health: {
        metrics: Partial<Record<"baseline" | "candidate" | "shadow", Metric>>;
        blockers: string[];
        needs_review: { request_id: string; finished_at: string }[];
    } | null;
}
export interface Proposal {
    id: string;
    action: Action;
    reason: string;
    expected_digest: string;
    endpoint?: string;
    policy?: Criteria;
}
export interface Preview {
    application_access?: ApplicationAccess | null;
    desired: Attempt["desired"];
    approval_sha256: string;
}
export function changeLabel(plan: Attempt["desired"]): string {
    if (plan.action === "rollback") return "restore baseline";
    if (plan.action === "shadow") return "start shadow";
    return plan.final ? "finish release" : "route " + plan.percent + "%";
}
export const nextStage = { 0: "10%", 10: "50%", 50: "100%", 100: "finish" };
export const percent = (value: number) =>
    new Intl.NumberFormat("en-US", {
        style: "percent",
        maximumFractionDigits: 5,
    }).format(value);
export const field =
    "block w-full min-w-0 rounded-md border bg-background px-3 py-2 text-sm";

export interface ShadowReceipt {
    request_id: string;
    stage_id: string;
    started_at: string;
    status: "pending" | "completed" | "failed" | "unknown";
    passed: boolean | null;
}

export interface ShadowSubmission {
    id: string;
    stageId: string;
    receipt?: ShadowReceipt;
    passed?: boolean;
    error?: string;
}

export function savedCheck(
    submission: ShadowSubmission,
    record: Release,
): ShadowReceipt | undefined {
    return [record.shadow_check, ...(record.recent_shadow_checks ?? [])].find(
        (item): item is ShadowReceipt =>
            item?.request_id === submission.id &&
            item.stage_id === submission.stageId,
    );
}

export function checkUnresolved(
    check: Pick<ShadowReceipt, "status" | "passed">,
) {
    return (
        check.status !== "failed" &&
        (check.status !== "completed" || typeof check.passed !== "boolean")
    );
}

export function checkLabel(check: Pick<ShadowReceipt, "status" | "passed">) {
    if (check.status === "pending") return "Still pending";
    if (check.status === "failed") return "Request failed";
    if (checkUnresolved(check)) return "Outcome unknown";
    return check.passed ? "Exact match" : "Answer differed";
}
