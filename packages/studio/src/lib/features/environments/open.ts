import type { Studio } from "#lib/state/studio.svelte.ts";

/**
 * Opens a workflow environment. Without its name the title is "Workflow environment"; the
 * view retitles itself once the record loads.
 */
export function openEnvironment(
    studio: Studio,
    environment: { id: string; name?: string },
): void {
    studio.openDetail({
        key: `environment:${environment.id}`,
        title: environment.name || "Workflow environment",
        label: "Workflow environment",
        view: "environment",
        params: { id: environment.id },
    });
}

/** Opens a workflow comparison report, which follows the run while it is active. */
export function openEnvironmentReport(
    studio: Studio,
    runId: string,
    missed?: string,
): void {
    const afterReview =
        studio.detail?.view === "reply-review" &&
        studio.detail.params?.id === runId;
    studio.openDetail({
        key: `environment-report:${runId}`,
        title: "Workflow comparison",
        label: "Recorded-path benchmark",
        view: "environment-report",
        params: {
            id: runId,
            ...(missed ? { missed } : {}),
            ...(afterReview ? { afterReview: "yes" } : {}),
        },
    });
}

/** Opens the evidence for one request of a comparison run. */
export function openComparisonRequest(
    studio: Studio,
    runId: string,
    requestId: string,
): void {
    studio.openDetail({
        key: `comparison-request:${runId}:${requestId}`,
        title: "Request evidence",
        label: "Comparison request",
        view: "comparison-request",
        params: { id: runId, request: requestId },
    });
}

/** Opens a run's saved results compared with a baseline model, the run's own by default. */
export function openPairedResults(
    studio: Studio,
    runId: string,
    baseline?: string,
): void {
    studio.openDetail({
        key: `paired-results:${runId}`,
        title: "Compare with baseline",
        label: "Saved results",
        view: "paired-results",
        params: baseline ? { id: runId, baseline } : { id: runId },
    });
}

/** Opens an environment's frozen final-test rules. */
export function openWorkflowRules(studio: Studio, environmentId: string): void {
    studio.openDetail({
        key: `workflow-rules:${environmentId}`,
        title: "Evaluation rules",
        label: "Final test",
        view: "workflow-rules",
        params: { id: environmentId },
    });
}

/** Opens a comparison run's cost plan. */
export function openWorkflowCosts(studio: Studio, runId: string): void {
    studio.openDetail({
        key: `workflow-costs:${runId}`,
        title: "Cost plan",
        label: "Workflow comparison",
        view: "workflow-costs",
        params: { id: runId },
    });
}

export {
    compareEnvironment,
    showEnvironmentPreview,
    startModelComparison,
} from "./comparisons/actions.ts";
export {
    downloadWorkflowRules,
    freezeWorkflowCriteria,
} from "./workflow/actions.ts";
