import type { Studio } from "#lib/state/studio.svelte.ts";

/**
 * Opens "Set final-test criteria" for the comparison preview in
 * `studio.environmentPreview`. Saving freezes the rules and opens a new preview.
 */
export async function freezeWorkflowCriteria(studio: Studio): Promise<void> {
    void studio;
    throw new Error("Final-test criteria are not available yet.");
}

/** Downloads a saved evaluation policy as JSON. */
export async function downloadWorkflowRules(
    studio: Studio,
    policyId: string,
): Promise<void> {
    void studio;
    void policyId;
    throw new Error("Final-test criteria are not available yet.");
}
