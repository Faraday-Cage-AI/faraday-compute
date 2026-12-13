import type { Studio } from "#lib/state/studio.svelte.ts";

export { freezeWorkflowCriteria } from "./criteria-form.ts";

/** Downloads a saved evaluation policy as JSON. */
export async function downloadWorkflowRules(
    studio: Studio,
    policyId: string,
): Promise<void> {
    const epoch = studio.epoch;
    const data = await studio.api<{ id: string }>(
        `/v1/environments/evaluation-policies/${encodeURIComponent(policyId)}`,
    );
    if (epoch === studio.epoch && studio.connected)
        studio.saveJson(data, `evaluation-rules-${data.id}.json`);
}
