import type { CheckedManagedRun, ManagedCatalog } from "../types.ts";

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
