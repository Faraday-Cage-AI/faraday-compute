import {
    validMetrics,
    type DatasetScore,
    type MatchedMetrics,
} from "./dataset-history.ts";

export const pageSize = 12;

export interface Choice {
    run: string;
    endpoint: string;
    label: string;
    row: DatasetScore;
}

type PairedScore = {
    candidate_run_id: string;
    candidate: string;
    candidate_requests_per_minute: number | null;
    counts: Parameters<typeof validMetrics>[1];
    metrics: MatchedMetrics;
};

export interface Summary {
    run_id: string;
    baseline: string;
    baseline_requests_per_minute: number | null;
    comparison_group: string;
    dataset_id: string;
    cost_scope: string;
    provider_verified: boolean;
    includes_full_operating_cost: boolean;
    model_requests_made: number;
    trials: number;
    unique_tasks: number;
    warmup_trials_per_model: number;
    rows: PairedScore[];
}

// Keep the run paired with its endpoint. Two revisions can reuse the same alias.
// The ledger can be corrected between loading the history and comparing it.
export function matchesSummary(
    data: Summary,
    dataset: string,
    group: string | null,
    reference: Choice,
    others: Choice[],
) {
    const { row } = reference;
    return (
        !!group &&
        data.comparison_group === group &&
        data.dataset_id === dataset &&
        data.baseline === reference.endpoint &&
        data.run_id === reference.run &&
        data.model_requests_made === 0 &&
        data.provider_verified === false &&
        data.includes_full_operating_cost === false &&
        data.cost_scope === "recorded_model_charges" &&
        data.trials === row.planned_cases &&
        Number.isSafeInteger(data.unique_tasks) &&
        data.unique_tasks > 0 &&
        data.unique_tasks <= data.trials &&
        data.warmup_trials_per_model === row.warmup_trials &&
        data.baseline_requests_per_minute ===
            (row.requests_per_minute ?? null) &&
        Array.isArray(data.rows) &&
        data.rows.length === others.length &&
        data.rows.every((pair, i) => {
            const entry = others[i];
            return (
                pair.candidate_run_id === entry.run &&
                pair.candidate === entry.endpoint &&
                pair.candidate_requests_per_minute ===
                    (entry.row.requests_per_minute ?? null) &&
                entry.row.warmup_trials === row.warmup_trials &&
                entry.row.planned_cases === data.trials &&
                row.warmup_trials > 0 ===
                    (pair.metrics.measured_usd !== undefined) &&
                validMetrics(pair.metrics, pair.counts, data.trials) &&
                pair.metrics.pass_rate.baseline === row.pass_rate &&
                pair.metrics.pass_rate.candidate === entry.row.pass_rate &&
                pair.metrics.p95_ms.baseline === row.p95_ms &&
                pair.metrics.p95_ms.candidate === entry.row.p95_ms
            );
        })
    );
}
