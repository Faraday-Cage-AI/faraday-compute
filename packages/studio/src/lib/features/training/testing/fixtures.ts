import type {
    CheckedManagedRun,
    ManagedCatalog,
    ManagedWorkflow,
} from "../types.ts";

/** The run ID `managedRun` uses unless a test replaces it. */
export const runId = "a".repeat(32);

/** A complete run response, like the one the original Studio tests used. */
export function managedRun(
    phase = "training",
    revision = 1,
): CheckedManagedRun {
    return {
        id: runId,
        revision,
        phase,
        request: {
            name: "first-run",
            model: "tiny",
            recipe: { method: "sft" },
            serving_requests: 100,
        },
        created_at: "2026-12-09T01:00:00Z",
        updated_at: "2026-12-09T02:00:00Z",
        progress: {},
        compute: [],
    };
}

/** A catalog of connected SageMaker compute, where saved weights can be served again. */
export function sagemakerCatalog(
    overrides: Partial<ManagedCatalog> = {},
): ManagedCatalog {
    return {
        models: [],
        available: true,
        execution: "aws-sagemaker",
        time_limits: { serving_seconds: 900 },
        ...overrides,
    };
}

/** A stopped run whose evaluation passed, with chat weights: it can be served again. */
export function savedExamples() {
    return {
        id: "d".repeat(64),
        project: "orders",
        name: "company-examples",
        kind: "datasets",
        evidence_kind: "customer",
        reviewed_upload: true,
        counts: { train: 37, dev: 10, test: 12 },
        metric: "exact_match",
        files: {
            "train.sft.jsonl": "1".repeat(64),
            "dev.eval.jsonl": "e".repeat(64),
            "test.eval.jsonl": "3".repeat(64),
        },
    };
}

export function servableRun(): CheckedManagedRun {
    return {
        ...managedRun("stopped"),
        progress: {
            artifact: { kind: "causal-lm" },
            evaluation: {
                passed: 4,
                total: 4,
                gate_passed: true,
                score: 1,
                min_score: 1,
            },
        },
    };
}

/** A successful response whose body is read as a Blob. */
export function blobResponse(blob: Blob): Response {
    return {
        status: 200,
        ok: true,
        headers: { get: () => null },
        blob: async () => blob,
        json: async () => {
            throw new Error("Not JSON");
        },
    } as unknown as Response;
}

/** The POST requests the Studio sent, oldest first. */
export function writesOf<T extends { options: RequestInit }>(
    calls: readonly T[],
): T[] {
    return calls.filter((call) => call.options.method === "POST");
}

/** Lets pending promise callbacks and one timer turn run. */
export function settle(): Promise<void> {
    return new Promise((resolve) => setTimeout(resolve, 0));
}

/** Runs and removes the recorded Studio timer with `delay`. Fails when there is none. */
export async function runTimer(
    timers: Map<number, { fn: () => unknown; delay: number }>,
    delay: number,
): Promise<void> {
    const entry = [...timers].find(([, timer]) => timer.delay === delay);
    if (!entry) throw new Error(`No ${delay} ms timer is scheduled`);
    timers.delete(entry[0]);
    await entry[1].fn();
}

/** A training quote with $2.37 fixed cost and one cent per request. */
export function gpuRates(hourly = "1.1") {
    return {
        region: "us-east-1",
        reviewed_on: "2026-12-12",
        training: { "ml.g5.xlarge": hourly, "ml.g6.xlarge": "1.4" },
        serving: { "ml.g5.xlarge": "1.2", "ml.g6.xlarge": "1.3" },
    };
}

export function retryReview(count: number, profile: string) {
    const workflow = {
        ...budgetReview(count, count).workflow,
        profile_sha256: profile,
    };
    return {
        workflow,
        capacity_retry: {
            max_serving_usd: "1.250000",
            workflow: {
                ...workflow,
                version_sha256: "e".repeat(64),
                stages: { ...workflow.stages, budget: "f".repeat(64) },
                limits_usd: {
                    ...workflow.limits_usd,
                    capacity_retry: "1.250000",
                    combined: (
                        Number(workflow.limits_usd.combined) + 1.25
                    ).toFixed(6),
                },
            },
        },
    };
}

export function budgetReview(
    count: number,
    limit: number,
    engine: "text" | "harbor" = "text",
) {
    const amount = (n: number) => (n / 100).toFixed(6);
    const total = (n: number) => ((237 + n) / 100).toFixed(6);
    const workflow: ManagedWorkflow = {
        version_sha256: count.toString(16).padStart(64, "0"),
        profile_sha256: "c".repeat(64),
        model_sha256: "2".repeat(64),
        training_file_sha256: "3".repeat(64),
        test_file_sha256: "4".repeat(64),
        harness_sha256: "5".repeat(64),
        engine,
        metric: "exact_match",
        minimum: 0.9,
        raw_order_check: false,
        serving_requests: count,
        limits_usd: {
            training: "1.20",
            evaluation_and_serving: "1.17",
            requests: amount(count),
            combined: total(count),
        },
        stages: {
            data: "d",
            training: "t",
            evaluation: "e",
            deployment: "s",
            budget: "b",
        },
    };

    const block = {
        reason: "project",
        available_usd: total(limit),
        required_usd: total(count),
        shortfall_usd: amount(count - limit),
    };
    return {
        workflow,
        compute_hold_usd: "2.370000",
        inference_hold_usd: amount(count),
        ...(count > limit
            ? {
                  launch_blocked: block,
                  launch_blockers: [block],
                  request_fit: {
                      serving_requests: limit,
                      inference_hold_usd: amount(limit),
                      total_hold_usd: total(limit),
                  },
              }
            : {}),
    };
}
