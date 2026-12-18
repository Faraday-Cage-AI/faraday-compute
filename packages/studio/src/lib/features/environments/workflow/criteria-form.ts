import { short } from "#lib/format/index.ts";
import {
    slugField,
    type FieldSpec,
    type FieldValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import { showEnvironmentPreview } from "../comparisons/actions.ts";
import type { BenchmarkPlan, EnvironmentPreview } from "../types.ts";
import type {
    EvaluationCriteria,
    EvaluationPolicies,
    EvaluationPolicy,
    PolicyCostPlan,
} from "./types.ts";

interface PreviewSpec {
    split?: string;
    max_cases?: number | "all";
    models: string[];
}

const previewSpec = (preview: EnvironmentPreview) =>
    (preview.plan.spec ?? {}) as unknown as PreviewSpec;

/** Whether the preview is an unstarted final test that has no frozen rules yet. */
export function canFreezeCriteria(
    preview: EnvironmentPreview | null,
): preview is EnvironmentPreview {
    return Boolean(
        preview &&
        !preview.started &&
        previewSpec(preview).split === "test" &&
        !preview.plan.evaluation_policy,
    );
}

/** The tools the selected test tasks use, sorted. */
export function criteriaTools(options: EvaluationPolicies): string[] {
    return [...new Set(options.task_set.tasks.flatMap((t) => t.tools))].sort();
}

/** Development cost plans for exactly the preview's models. */
export function matchingCostPlans(
    options: EvaluationPolicies,
    models: readonly string[],
): PolicyCostPlan[] {
    const wanted = [...models].sort().join("\n");
    return options.cost_plans.filter(
        (plan) =>
            plan.spec.models
                .map((m) => m.endpoint)
                .sort()
                .join("\n") === wanted,
    );
}

export function criteriaFields(
    options: EvaluationPolicies,
    tools: readonly string[],
    costPlans: readonly PolicyCostPlan[],
): FieldSpec[] {
    const groups = new Set(options.task_set.tasks.map((t) => t.group)).size;
    return [
        slugField("name", "Name", "final-test"),
        {
            name: "min_pass_rate",
            label: "Minimum pass rate (%)",
            type: "number",
            value: 90,
            min: 0,
            max: 100,
            step: 0.1,
            required: true,
        },
        {
            name: "min_independent_groups",
            label: "Minimum independent groups",
            type: "number",
            value: 1,
            min: 1,
            max: groups,
            required: true,
            hint: `${groups} groups in the selected test tasks. Repeated trials do not add independent groups.`,
        },
        {
            name: "independence_ref",
            label: "Test independence review",
            type: "textarea",
            rows: 2,
            maxLength: 2000,
            required: true,
            hint: "Link or reference to the review confirming this test set was kept out of training and model selection.",
        },
        {
            name: "independence_reviewed",
            label: "I reviewed test independence and these criteria before using this test set.",
            type: "checkbox",
            required: true,
        },
        {
            name: "max_rollout_p95_ms",
            label: "Maximum recorded rollout p95 (ms)",
            type: "number",
            min: 0.001,
            max: 1e9,
            step: 0.001,
            advanced: true,
            hint: "Includes the model's recorded task rollout, not live ERP/tool latency.",
        },
        {
            name: "min_group_confidence",
            label: "Minimum group pass-rate lower bound (%)",
            type: "number",
            min: 0,
            max: 100,
            step: 0.1,
            advanced: true,
            hint: "95% Wilson lower bound. A group passes only when every measured trial in it passes.",
        },
        {
            name: "critical_tasks",
            label: "Tasks that must always pass",
            type: "choices",
            value: [],
            advanced: true,
            options: options.tasks.map((t) => ({
                value: t.id,
                label: t.label,
            })),
        },
        ...tools.map((tool, i): FieldSpec => ({
            name: `tool_${i}`,
            label: `${tool} · minimum pass rate (%)`,
            type: "number",
            min: 0,
            max: 100,
            step: 0.1,
            advanced: true,
        })),
        ...(costPlans.length
            ? ([
                  {
                      name: "cost_plan",
                      label: "Development cost assumptions",
                      value: "",
                      advanced: true,
                      options: [
                          { value: "", label: "No cost criterion" },
                          ...costPlans.map((plan, i) => ({
                              value: String(i),
                              label: `Version ${plan.revision} · ${short(plan.run_id)}`,
                          })),
                      ],
                  },
                  {
                      name: "max_cost_per_pass_usd",
                      label: "Maximum estimated cost per passing task (USD)",
                      type: "number",
                      min: 0,
                      max: 1e9,
                      step: 0.000001,
                      advanced: true,
                      hint: "Uses the frozen cost assumptions and final-test outcomes at expected monthly volume.",
                  },
              ] satisfies FieldSpec[])
            : []),
    ];
}

/** A percentage entry as the fraction the server stores, such as "0.900000". */
const rate = (value: unknown) => (Number(value) / 100).toFixed(6);

/** The criteria to freeze. Throws when only one of a cost plan and a ceiling is chosen. */
export function criteriaBody(
    values: FieldValues,
    tools: readonly string[],
    costPlans: readonly PolicyCostPlan[],
): EvaluationCriteria {
    const criteria: EvaluationCriteria = {
        min_pass_rate: rate(values.min_pass_rate),
        min_independent_groups: values.min_independent_groups as number,
        independence_ref: values.independence_ref as string,
        independence_reviewed: values.independence_reviewed as boolean,
        critical_tasks: (values.critical_tasks as string[] | undefined) || [],
        tool_slices: tools.flatMap((tool, i) =>
            values[`tool_${i}`] === undefined
                ? []
                : [{ tool, min_pass_rate: rate(values[`tool_${i}`]) }],
        ),
    };
    if (values.max_rollout_p95_ms !== undefined)
        criteria.max_rollout_p95_ms = values.max_rollout_p95_ms as number;
    if (values.min_group_confidence !== undefined)
        criteria.min_group_confidence = rate(values.min_group_confidence);
    const cost =
        values.cost_plan === undefined || values.cost_plan === ""
            ? null
            : costPlans[Number(values.cost_plan)];
    if (Boolean(cost) !== (values.max_cost_per_pass_usd !== undefined))
        throw new Error("Choose a cost plan and a cost ceiling together.");
    if (cost) {
        criteria.cost_plan = {
            run_id: cost.run_id,
            revision: cost.revision,
            digest: cost.digest,
        };
        criteria.max_cost_per_pass_usd = String(values.max_cost_per_pass_usd);
    }
    return criteria;
}

/**
 * Opens "Set final-test criteria" for the comparison preview in
 * `studio.environmentPreview`. Saving freezes the rules under one id per opening, then
 * opens a new preview that applies them; nothing runs until that preview is approved.
 */
export async function freezeWorkflowCriteria(studio: Studio): Promise<void> {
    const preview = studio.environmentPreview as EnvironmentPreview | null;
    if (!canFreezeCriteria(preview)) return;
    const epoch = studio.epoch;
    const generation = studio.viewGeneration;
    const detailKey = studio.detail?.key;
    const spec = previewSpec(preview);
    const options = await studio.api<EvaluationPolicies>(
        `/v1/environments/${encodeURIComponent(preview.id)}/evaluation-policies?max_cases=${spec.max_cases}`,
    );
    if (
        preview !== studio.environmentPreview ||
        epoch !== studio.epoch ||
        !studio.connected ||
        generation !== studio.viewGeneration ||
        !detailKey ||
        studio.detail?.key !== detailKey
    )
        return;
    if (options.test_used)
        throw new Error(
            "This test partition was already used. Open its existing report.",
        );
    const tools = criteriaTools(options);
    const costPlans = matchingCostPlans(options, spec.models);
    const requestId = crypto.randomUUID();
    const environmentPath = `/v1/environments/${encodeURIComponent(preview.id)}`;

    const request: FormRequest = {
        title: "Set final-test criteria",
        description:
            "Saving freezes these choices. Review the comparison separately before any model calls.",
        fields: criteriaFields(options, tools, costPlans),
        submitLabel: "Save criteria",
        advancedLabel: "Critical tasks, tool coverage, latency and cost",
        async onSubmit(values) {
            const saving = studio.viewGeneration;
            const current = () =>
                epoch === studio.epoch &&
                studio.connected &&
                preview === studio.environmentPreview &&
                studio.form === request &&
                saving === studio.viewGeneration;
            if (!current())
                throw new Error(
                    "Reopen the comparison before saving criteria.",
                );
            const criteria = criteriaBody(values, tools, costPlans);
            const record = await studio.post<EvaluationPolicy>(
                `${environmentPath}/evaluation-policies`,
                {
                    id: requestId,
                    name: values.name,
                    comparison: preview.plan.spec,
                    approved_plan: preview.plan.approval_digest,
                    criteria,
                },
            );
            if (!current()) return;
            const plan = await studio.post<BenchmarkPlan>(
                `${environmentPath}/benchmark-plan`,
                { ...record.comparison, evaluation_policy_id: record.id },
            );
            if (current()) showEnvironmentPreview(studio, preview.id, plan);
        },
    };
    studio.openForm(request);
}
