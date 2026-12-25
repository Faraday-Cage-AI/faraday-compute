import type { Studio } from "#lib/state/studio.svelte.ts";
import type { TrainingRecords } from "./types.ts";

/** What an imported cloud training receipt recorded. */
export interface TrainingRecordSpec {
    name: string;
    provider?: string;
    region?: string;
    provider_job_name?: string;
    completed_at?: string;
    observed_at?: string;
    model: string;
    model_revision?: string;
    method: string;
    adapter: string;
    evidence_kind?: string;
    data_permission_ref?: string;
    task?: string;
    training_dataset_sha256?: string;
    train_examples?: number;
    dev_examples?: number;
    test_examples?: number;
    optimizer_steps?: number;
    instance_type?: string;
    accelerator?: string;
    program_seconds?: number;
    elapsed_seconds?: number;
    billable_seconds?: number;
    training_compute_estimate_usd?: string | null;
    price_ref?: string;
    artifact_sha256?: string;
    artifact_ref?: string;
    evaluation: {
        dataset_sha256?: string;
        metric?: string;
        total: number;
        baseline_passed: number;
        trained_passed: number;
        benchmarks?: {
            model: string;
            variant: "base" | "trained" | "packed" | "reference";
            scope: "worker" | "endpoint";
            precision: string;
            gpu_count: number;
            batch_size: number;
            instance_type: string;
            passed: number;
            total: number;
            p50_task_ms: number;
            p95_task_ms: number;
            active_compute_estimate_usd: string;
        }[];
    };
    hosting_attempts?: number;
    hosting_outcome?: string;
    source_receipt_sha256?: string;
    [key: string]: unknown;
}

/** A recorded cloud run, as `/v1/training-records` lists it. */
export interface TrainingRecord {
    id: string;
    spec: TrainingRecordSpec;
    measurements?: {
        benchmark: NonNullable<
            TrainingRecordSpec["evaluation"]["benchmarks"]
        >[number];
        observed_at: string;
        compute_seconds: number;
        compute_estimate_usd: string;
        cost_basis: "billable" | "provision_to_removal";
        startup_seconds?: number | null;
        worker_http?: boolean;
        earlier_placements?: {
            outcome:
                | "capacity_unavailable"
                | "stopped_before_allocation"
                | "worker_startup_failed";
            elapsed_seconds: number;
            compute_upper_bound_usd: string;
        }[];
    }[];
    measurement_error?: boolean;
    imported_at?: string;
    imported_by?: string;
    digest?: string;
    [key: string]: unknown;
}

// Past cloud receipts remain distinct from controller-owned runs and live endpoints.
export function newTrainingRecords(): TrainingRecords {
    return { items: [], errors: [], next_cursor: null, error: "" };
}

/** Never rejects. A failed read keeps the last records with an error message. */
export async function readTrainingRecords(
    studio: Studio,
): Promise<TrainingRecords> {
    try {
        const result = await studio.api<TrainingRecords | null>(
            "/v1/training-records?limit=100",
        );
        if (
            result &&
            Array.isArray(result.items) &&
            Array.isArray(result.errors)
        )
            return { ...result, error: "" };
    } catch {
        // Falls through to the saved records below.
    }
    return {
        ...studio.trainingRecords,
        error: "Recorded training could not be refreshed. Showing the last saved state.",
    };
}

/**
 * Reads the recorded runs again into `studio.trainingRecords`. A read that settles after
 * the connection changed is dropped. Returns whether it applied.
 */
export async function refreshTrainingRecords(studio: Studio): Promise<boolean> {
    const epoch = studio.epoch;
    const next = await readTrainingRecords(studio);
    if (epoch !== studio.epoch || !studio.connected) return false;
    studio.trainingRecords = next;
    return true;
}

/** The records in `studio.trainingRecords`, typed. */
export function trainingRecordItems(
    records: Pick<TrainingRecords, "items">,
): TrainingRecord[] {
    return records.items as unknown as TrainingRecord[];
}

/** The text the recorded runs search matches. */
export function trainingRecordFilterText(r: TrainingRecord): string {
    return [
        r.spec?.name,
        r.spec?.model,
        r.spec?.provider_job_name,
        ...[
            ...(r.spec?.evaluation?.benchmarks ?? []),
            ...(r.measurements ?? []).map((m) => m.benchmark),
        ].flatMap((b) => [b.model, b.instance_type, b.precision]),
    ]
        .filter(Boolean)
        .join(" ");
}

/** Whether the trained model passed fewer held-out cases than the base model. */
export function belowBaseModel(spec: TrainingRecordSpec): boolean {
    return spec.evaluation.trained_passed < spec.evaluation.baseline_passed;
}

const hostingOutcomes: Record<string, string> = {
    not_attempted: "Not attempted",
    capacity_unavailable: "Cloud capacity unavailable",
    stopped: "Stopped",
    failed: "Failed",
};

/** The recorded hosting outcome in words, "Not verified" for anything else. */
export function hostingOutcome(outcome: unknown): string {
    return typeof outcome === "string" &&
        Object.hasOwn(hostingOutcomes, outcome)
        ? hostingOutcomes[outcome]
        : "Not verified";
}

/** Seconds with at most one decimal, such as "1,101.5 s". */
export function recordSeconds(seconds: unknown): string {
    return `${Number(seconds).toLocaleString(undefined, { maximumFractionDigits: 1 })} s`;
}
