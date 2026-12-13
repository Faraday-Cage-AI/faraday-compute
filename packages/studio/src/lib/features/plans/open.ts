import type { Studio } from "#lib/state/studio.svelte.ts";

/** What opening a plan needs: its id, and its name and kind when the opener has them. */
export interface PlanReference {
    id: string;
    spec?: { name?: string; kind?: string } | null;
}

/** The detail label of a plan, such as "training plan". */
export function planLabel(plan: PlanReference): string {
    const kind = plan.spec?.kind;
    return kind ? `${kind} plan` : "Plan";
}

/** Opens the plan's detail view. */
export function openPlan(studio: Studio, plan: PlanReference): void {
    studio.openDetail({
        key: `plan:${plan.id}`,
        title: plan.spec?.name || plan.id,
        label: planLabel(plan),
        view: "plan",
        params: { id: plan.id },
    });
}

/** Opens the steps that stage a training plan's inputs on a private host. */
export function openTrainingInputs(studio: Studio, plan: PlanReference): void {
    studio.openDetail({
        key: `plan-training-inputs:${plan.id}`,
        title: "Prepare training inputs",
        label: plan.spec?.name || plan.id,
        view: "plan-training-inputs",
        params: { id: plan.id },
    });
}
