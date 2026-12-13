import type { EnvironmentReport, Environments } from "../../types.ts";
import type { WorkflowEnvironmentSummary } from "../list.ts";

/** A saved environment like the old list tests used. `usable: false` blocks its source. */
export function environment(
    id: string,
    name: string,
    origin = "synthetic",
    usable = true,
): WorkflowEnvironmentSummary {
    return {
        id,
        name,
        evidence_kind: origin,
        counts: { train: 32, dev: 10, test: 18 },
        tool_names: ["erp.get_order", "code.read_function"],
        source_eligibility: {
            usable,
            state: usable ? "eligible" : "blocked",
            reason: usable ? "Approved." : "A source trace was withdrawn.",
        },
    };
}

/** A workflow comparison run of `environmentId` with 20 of up to 24 responses. */
export function comparison(
    id: string,
    environmentId: string,
    status = "completed",
): EnvironmentReport {
    return {
        id,
        status,
        created_at: "2026-12-10T00:00:00Z",
        responses_received: 20,
        plan: {
            environment_id: environmentId,
            evidence_kind: "synthetic",
            maximum_model_requests: 24,
            spec: { models: ["base", "candidate"], split: "dev" },
        },
    };
}

export function environments(
    items: WorkflowEnvironmentSummary[],
    errors: unknown[] = [],
): Environments {
    return { items, errors };
}
