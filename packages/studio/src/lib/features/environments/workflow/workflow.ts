import { budgetMoney } from "#lib/format/index.ts";
import type {
    ActivityComparison,
    ActivityDraft,
    ActivityPlan,
    WorkflowActivity,
    WorkflowCollection,
    WorkflowEnvironment,
} from "./types.ts";

/** What a collection of saved work says above its records, if anything. */
export interface CollectionNotice {
    /** The collection could not be loaded, or is damaged. */
    alert?: string;
    hint?: string;
}

function damaged(collection: WorkflowCollection<unknown>): boolean {
    return Boolean(collection.errors.length || collection.unreadable_records);
}

export function workflowCollectionNotice(
    collection: WorkflowCollection<unknown>,
    label: string,
): CollectionNotice {
    if (collection.unavailable)
        return {
            alert: `${label} could not be loaded. Refresh this workflow to try again.`,
        };
    const notice: CollectionNotice = {};
    if (damaged(collection))
        notice.alert = `Some ${label.toLowerCase()} are unavailable or changed. This view is incomplete; ask the operator to inspect the saved records.`;
    if (collection.truncated)
        notice.hint = `Showing the latest 50 ${label.toLowerCase()} for this data version.`;
    return notice;
}

/** The button of the next step: reload this workflow, open a report or compare models. */
export type NextStepAction =
    | { kind: "refresh"; label: "Refresh workflow" }
    | { kind: "report"; label: string; runId: string }
    | { kind: "compare"; label: "Compare models" };

export interface NextStep {
    title: string;
    text: string;
    action: NextStepAction | null;
}

const activeStates = ["queued", "running", "stopping"];

export function workflowNextStep(activity: WorkflowActivity): NextStep {
    if (!activity.source_eligibility.usable)
        return {
            title: "Review source permissions",
            text: "New comparisons and training are blocked until permissions are restored.",
            action: null,
        };
    if (
        [activity.comparisons, activity.drafts, activity.plans].some(
            (c) => c.unavailable || damaged(c),
        )
    )
        return {
            title: "Some records could not be loaded",
            text: "Refresh to check the latest state.",
            action: { kind: "refresh", label: "Refresh workflow" },
        };
    const items = activity.comparisons.items;
    const running = items.find((r) => activeStates.includes(r.state));
    if (running)
        return {
            title: "Comparison running",
            text: "",
            action: {
                kind: "report",
                label: "Follow comparison",
                runId: running.id,
            },
        };
    if (!items.length)
        return {
            title: "Run a baseline",
            text: "Compare existing models on your held-out tasks.",
            action: { kind: "compare", label: "Compare models" },
        };
    return {
        title: "Review your results",
        text: "Check task success, tool coverage and cost.",
        action: {
            kind: "report",
            label: "Review latest comparison",
            runId: items[0].id,
        },
    };
}

/** "3 runs", "1 draft", "50+ job plans" or "Unavailable". */
export function workflowTally(
    collection: WorkflowCollection<unknown>,
    noun: string,
): string {
    if (collection.unavailable) return "Unavailable";
    const count = collection.items.length;
    const plural = count === 1 && !collection.truncated ? "" : "s";
    return `${count}${collection.truncated ? "+" : ""} ${noun}${plural}`;
}

/** What an empty collection says, or nothing when it could not be loaded at all. */
export function workflowEmptyText(
    collection: WorkflowCollection<unknown>,
    noun: string,
): string {
    if (collection.unavailable) return "";
    return damaged(collection)
        ? `No available ${noun} in this view.`
        : `No ${noun} yet.`;
}

export const workflowMethodLabels: Record<string, string> = {
    sft_env: "Workflow SFT",
    grpo_env: "Workflow RL",
    sft: "SFT",
    dpo: "DPO",
    grpo: "GRPO",
    reward: "Reward model",
};

export const workflowMethod = (method: string) =>
    workflowMethodLabels[method] || method;

/** A learning draft's method, revision and model choice. */
export function draftSummary(draft: ActivityDraft): string {
    const model = draft.spec.model_choice
        ? ` · ${draft.spec.model_choice}`
        : "";
    return `${workflowMethod(draft.spec.method)} · revision ${draft.revision}${model}`;
}

/** A job plan's method and compute cap. */
export function planSummary(plan: ActivityPlan): string {
    const cap = plan.compute_budget
        ? ` · compute cap $${plan.compute_budget.max_compute_usd}`
        : "";
    return workflowMethod(plan.method) + cap;
}

export function environmentProtocol(protocol: unknown): string {
    if (protocol === "direct_answer") return "Direct answers";
    return protocol === "native_tools" ? "Native tool calls" : "JSON actions";
}

/** One model's outcome in a comparison, after its name. */
export function comparisonScore(
    score: ActivityComparison["summary"][number],
): string {
    return `${score.passed} / ${score.planned_cases} tasks passed · ${score.completed_cases} evaluated${score.coverage_gaps ? ` · ${score.coverage_gaps} coverage gaps` : ""}`;
}

/** What a comparison held and was charged. The provider's bill is never verified. */
export function comparisonCosts(run: ActivityComparison): string {
    const costs = run.request_costs;
    return `Budget held: ${budgetMoney(costs.held_usd)} · charges entered: ${budgetMoney(costs.recorded_charges_usd)}${costs.awaiting_charge_review ? ` · ${costs.awaiting_charge_review} awaiting charge review` : ""}${costs.unrecorded_accounting ? " · some accounting is missing" : ""}. Provider bill not verified.`;
}

export function reviewedTasks(environment: WorkflowEnvironment): number {
    const c = environment.counts;
    return c.train + c.dev + c.test;
}

/** The environment's data facts, as label and value pairs. */
export function environmentFacts(
    environment: WorkflowEnvironment,
    metric: (value: unknown) => string,
): [string, string][] {
    const { counts, group_counts: groups } = environment;
    return [
        ["Training", `${counts.train} tasks · ${groups.train} groups`],
        ["Development", `${counts.dev} tasks · ${groups.dev} groups`],
        ["Test", `${counts.test} tasks · ${groups.test} groups`],
        ["Tools", environment.tool_names.join(", ") || "No tools"],
        ["Reward", "All recorded actions completed + reviewed answer matched"],
        ["Answer metric", metric(environment.metric)],
    ];
}
