import type { Studio } from "#lib/state/studio.svelte.ts";
import type { CostPlan, CostPlanSpec } from "./types.ts";

/**
 * A planning amount in dollars with up to 8 decimals, "< $0.00000001" for smaller
 * positive amounts, and "Unknown" for anything that is not a finite number. Zero stays
 * "$0", so an entered zero never reads as unknown.
 */
export function workflowCostMoney(value: unknown): string {
    if (
        !["number", "string"].includes(typeof value) ||
        String(value).trim() === "" ||
        !Number.isFinite(Number(value))
    )
        return "Unknown";
    const amount = Number(value);
    if (amount > 0 && amount < 0.00000001) return "< $0.00000001";
    return "$" + amount.toLocaleString(undefined, { maximumFractionDigits: 8 });
}

export const costScenarioNames: Record<string, string> = {
    low: "Low",
    expected: "Expected",
    peak: "Peak",
};

/** Names of the inputs a projection can be missing. */
export function costInputTitles(plan: CostPlan): Record<string, string> {
    return {
        ...Object.fromEntries(plan.fields.map((f) => [f.key, f.label])),
        complete_comparison: "Complete comparison",
        current_source_approval: "Current source approval",
        current_cost_basis: "Current charges",
        reviewed_request_charges: "Reviewed request charges",
    };
}

/** What one model's comparison measured, and how its request costs are counted. */
export function observedCosts(
    observed: CostPlan["basis"]["models"][number],
    billing: string,
): string {
    const requests =
        billing === "included_in_hosting"
            ? "Request costs included in hosting"
            : `${workflowCostMoney(observed.inference_per_task_usd)} measured request cost / task`;
    return `${observed.passed} / ${observed.measured_trials} measured trials passed · ${observed.independent_tasks} independent tasks · ${requests}`;
}

/** The volumes line under the actions. */
export function costVolumes(plan: CostPlan): string {
    const s = plan.spec;
    const n = (value: unknown) => Number(value).toLocaleString();
    return `${n(s.monthly_tasks_low)} / ${n(s.monthly_tasks_expected)} / ${n(s.monthly_tasks_peak)} attempts per month · Setup spread over ${s.amortization_months} months${plan.record ? ` · Saved version ${plan.revision}` : " · Unsaved starting volumes"}`;
}

const costPlanPath = (runId: string) =>
    `/v1/environments/reports/${encodeURIComponent(runId)}/cost-plan`;

export function loadCostPlan(studio: Studio, runId: string): Promise<CostPlan> {
    return studio.api<CostPlan>(costPlanPath(runId));
}

/**
 * The open cost plan as a form or action sees it. `current()` is false once the view
 * closed, another record opened or the connection changed; `apply` shows a saved plan.
 */
export interface CostPlanHandle {
    readonly runId: string;
    readonly data: CostPlan;
    current(): boolean;
    apply(data: CostPlan): void;
}

/**
 * Saves `spec` against the basis and revision on screen, so a newer save or changed
 * charges are refused. A reply that arrives after another view or form opened is dropped.
 */
export async function saveCostPlan(
    studio: Studio,
    handle: CostPlanHandle,
    spec: CostPlanSpec,
): Promise<void> {
    if (!handle.current())
        throw new Error("Reopen the cost plan before saving.");
    const generation = studio.viewGeneration;
    const data = await studio.post<CostPlan>(costPlanPath(handle.runId), {
        basis_digest: handle.data.basis.digest,
        expected_revision: handle.data.revision,
        spec,
    });
    if (!handle.current() || generation !== studio.viewGeneration) return;
    handle.apply(data);
}

/** Downloads the saved cost plan, or its history, as JSON. */
export async function downloadCostPlan(
    studio: Studio,
    handle: CostPlanHandle,
    history: boolean,
): Promise<void> {
    const generation = studio.viewGeneration;
    const data = await studio.api(
        `${costPlanPath(handle.runId)}${history ? "/history" : ""}`,
    );
    if (!handle.current() || generation !== studio.viewGeneration) return;
    studio.saveJson(
        data,
        `workflow-cost-${history ? "history-" : ""}${handle.runId}.json`,
    );
}
