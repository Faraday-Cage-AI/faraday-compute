import type { Studio } from "#lib/state/studio.svelte.ts";

/**
 * Inference detail views other code opens. Each track's registry renders them:
 * playground (`inference-request`, `inference-quickstart`, `inference-aws-plan`), setup
 * (`inference-setup`, `inference-setups`), budgets (`inference-budgets`,
 * `inference-budget`) and access (`inference-aliases`, `inference-alias`,
 * `inference-applications`). `runId` is set when the view was opened from a workflow
 * comparison, so it can offer a way back to that comparison.
 */

/** Opens a request's metadata, with its charge details. */
export function openInferenceRequest(
    studio: Studio,
    id: string,
    runId = "",
): void {
    studio.openDetail({
        key: `inference-request:${id}`,
        title: `Request ${id.slice(0, 8)}`,
        label: "Metadata only",
        view: "inference-request",
        params: runId ? { id, runId } : { id },
    });
}

/** Opens the copyable client code for the chosen model. Sends no model request. */
export function openInferenceQuickstart(studio: Studio): void {
    studio.openDetail({
        key: "inference-quickstart",
        title: "Use API",
        label: "Inference",
        view: "inference-quickstart",
    });
}

/** Opens the proposed AWS access policies of an endpoint. Changes nothing in AWS. */
export function openInferenceAwsPlan(studio: Studio, name: string): void {
    studio.openDetail({
        key: `inference-aws-plan:${name}`,
        title: "Review AWS access",
        label: "No resources changed",
        view: "inference-aws-plan",
        params: { name },
    });
}

/** Opens endpoint setup: a new endpoint, AWS first. */
export function openInferenceSetup(studio: Studio): void {
    studio.openDetail({
        key: "inference-setup",
        title: "Add endpoint",
        label: "Inference",
        view: "inference-setup",
    });
}

/** Opens the saved endpoint setups. */
export function openInferenceSetups(studio: Studio): void {
    studio.openDetail({
        key: "inference-setups",
        title: "Saved setups",
        label: "Inference",
        view: "inference-setups",
    });
}

/** Opens the budget list. */
export function openInferenceBudgets(studio: Studio): void {
    studio.openDetail({
        key: "inference-budgets",
        title: "Budgets",
        label: "Inference",
        view: "inference-budgets",
    });
}

/** Opens one budget's review: totals, holds and charges. */
export function openInferenceBudget(
    studio: Studio,
    name: string,
    runId = "",
): void {
    studio.openDetail({
        key: `inference-budget:${name}`,
        title: name,
        label: "Budget",
        view: "inference-budget",
        params: runId ? { name, runId } : { name },
    });
}

/** Opens the model names. */
export function openInferenceAliases(studio: Studio): void {
    studio.openDetail({
        key: "inference-aliases",
        title: "Model names",
        label: "Inference",
        view: "inference-aliases",
    });
}

/** Opens one model name. */
export function openInferenceAlias(studio: Studio, name: string): void {
    studio.openDetail({
        key: `inference-alias:${name}`,
        title: name,
        label: "Model name",
        view: "inference-alias",
        params: { name },
    });
}

/** Opens application access: scoped secrets and teammate access. */
export function openInferenceApplications(studio: Studio): void {
    studio.openDetail({
        key: "inference-applications",
        title: "Application access",
        label: "Inference",
        view: "inference-applications",
    });
}
