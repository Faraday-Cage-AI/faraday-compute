import type { Studio } from "#lib/state/studio.svelte.ts";
import type { PlanKind } from "./types.ts";

export interface NewPlanOptions {
    kind: PlanKind;
    /** The training method, such as "sft", for training plans. */
    method?: string;
    /** A dataset to fill in, as "Evaluate this dataset" and "Train with these examples" do. */
    datasetId?: string;
}

/**
 * Opens the form that creates a plan of `options.kind` from the API schema. Creating a plan
 * never starts a workload. Opens nothing while Studio is not connected.
 */
export async function openNewPlan(
    studio: Studio,
    options: NewPlanOptions,
): Promise<void> {
    void studio;
    void options;
    throw new Error("Creating plans is not available yet.");
}
