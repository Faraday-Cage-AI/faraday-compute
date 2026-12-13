import type { Studio } from "#lib/state/studio.svelte.ts";
import type { BenchmarkPlan, BenchmarkSpec } from "../types.ts";

/**
 * Starts a model comparison: the environment chooser when several environments are
 * eligible, the comparison form when one is, or the "Compare with frontier models" view
 * when no model endpoint exists. `model` preselects an endpoint by name.
 */
export function startModelComparison(studio: Studio, model?: string): void {
    void studio;
    void model;
    throw new Error("Model comparisons are not available yet.");
}

/**
 * Opens the comparison form for an environment. `previous` restores earlier choices (a
 * new review never reuses an approval). Returns false when the form did not open.
 */
export function compareEnvironment(
    studio: Studio,
    environmentId: string,
    previous?: Partial<BenchmarkSpec>,
): boolean {
    void studio;
    void environmentId;
    void previous;
    throw new Error("Model comparisons are not available yet.");
}

/**
 * Keeps `plan` as `studio.environmentPreview` and opens its review ("Review comparison",
 * view `environment-preview`). Nothing runs or is charged until the person approves.
 */
export function showEnvironmentPreview(
    studio: Studio,
    environmentId: string,
    plan: BenchmarkPlan,
): void {
    void studio;
    void environmentId;
    void plan;
    throw new Error("Comparison previews are not available yet.");
}
