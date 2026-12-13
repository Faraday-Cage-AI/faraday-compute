export interface Environments {
    items: Record<string, unknown>[];
    errors: unknown[];
    /** The server returned only the first page of environments. */
    truncated?: boolean;
}

/** A workflow comparison run as `/v1/environment-runs/{id}` returns it. */
export interface EnvironmentReport {
    id?: string;
    status?: string;
    plan?: BenchmarkPlan;
    [key: string]: unknown;
}

export type EnvironmentWorker = Record<string, unknown>;

/** What a person chose for a comparison: models, case counts, budgets and rules. */
export interface BenchmarkSpec {
    environment_id?: string;
    [key: string]: unknown;
}

/** A comparison plan as the preview endpoint returns it. Nothing has run or been charged. */
export interface BenchmarkPlan {
    id?: string;
    environment_id?: string;
    spec?: BenchmarkSpec;
    ready?: boolean;
    blockers?: unknown[];
    approval_digest?: string;
    evaluation_policy?: Record<string, unknown> | null;
    [key: string]: unknown;
}

/**
 * The comparison under review. `runId` is set once it starts; `needsReview` marks a
 * preview that changed and must be approved again.
 */
export interface EnvironmentPreview {
    id: string;
    plan: BenchmarkPlan;
    runId: string;
    started: boolean;
    needsReview: boolean;
}
