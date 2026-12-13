import type { Studio } from "#lib/state/studio.svelte.ts";
import { showEnvironmentPreview } from "../comparisons/actions.ts";
import { openEnvironmentReport } from "../open.ts";
import type { BenchmarkPlan } from "../types.ts";
import type { EvaluationPolicies, EvaluationPolicy } from "./types.ts";

/** Reads an environment's saved final-test rules. */
export function loadWorkflowRules(
    studio: Studio,
    environmentId: string,
): Promise<EvaluationPolicies> {
    return studio.api<EvaluationPolicies>(
        `/v1/environments/${encodeURIComponent(environmentId)}/evaluation-policies`,
    );
}

/** What the rules table says about a rule set. */
export function workflowRuleState(
    rule: Pick<EvaluationPolicy, "run_id">,
    testUsed: boolean,
): string {
    if (rule.run_id) return "Used";
    return testUsed ? "Test used by another run" : "Ready for preview";
}

/**
 * Opens a saved rule set: the report of the run that used it, or otherwise a new
 * comparison preview that applies it. Does nothing once `current()` turns false.
 */
export async function reviewWorkflowRule(
    studio: Studio,
    policyId: string,
    current: () => boolean,
): Promise<void> {
    const record = await studio.api<EvaluationPolicy>(
        `/v1/environments/evaluation-policies/${encodeURIComponent(policyId)}`,
    );
    if (!current()) return;
    if (record.run_id) return openEnvironmentReport(studio, record.run_id);
    const plan = await studio.post<BenchmarkPlan>(
        `/v1/environments/${encodeURIComponent(record.environment_id)}/benchmark-plan`,
        { ...record.comparison, evaluation_policy_id: record.id },
    );
    if (current()) showEnvironmentPreview(studio, record.environment_id, plan);
}
