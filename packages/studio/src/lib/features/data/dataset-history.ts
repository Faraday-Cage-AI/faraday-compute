export interface DatasetScore {
    endpoint: string;
    model: string | null;
    revision: string | null;
    planned_cases: number;
    completed_cases: number;
    passed: number;
    complete: boolean;
    pass_rate: number | null;
    p50_ms: number | null;
    p95_ms: number | null;
    tokens: number | null;
    recorded_usd: string | null;
    usd_per_correct: string | null;
    estimated_tokens_usd: string | null;
    warmup_trials: number;
    request_failures: number;
}

export interface DatasetRun {
    id: string;
    created_at: string;
    status: string;
    comparison_group: string | null;
    split: "dev" | "test";
    split_size: number;
    unique_tasks: number | null;
    repetitions: number;
    metric: string;
    grader: string | null;
    original_prompt_only: boolean;
    rows: DatasetScore[];
}

export interface DatasetPage {
    dataset_id: string;
    items: DatasetRun[];
    next_offset: number | null;
    model_requests_made: 0;
}

/** Preserve both the base and the adapter when showing a combined revision. */
export function displayRevision(revision: string) {
    const parts = revision.split("+");
    if (
        parts.length > 2 ||
        !parts.every((part) => /^[a-f0-9]{32,64}$/i.test(part))
    )
        return revision;
    return parts.map((part) => part.slice(0, 8)).join(" + ");
}

export function groupedScores(runs: DatasetRun[]) {
    const groups = new Map<string, DatasetRun[]>();
    for (const run of runs) {
        const key = run.comparison_group ?? "legacy-" + run.id;
        const group = groups.get(key);
        if (group) group.push(run);
        else groups.set(key, [run]);
    }
    return Array.from(groups.values());
}

export function milliseconds(value: number | null) {
    if (value == null) return "Unknown";
    return (
        value.toLocaleString(undefined, { maximumFractionDigits: 1 }) + " ms"
    );
}
