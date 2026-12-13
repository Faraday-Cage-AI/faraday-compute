import type { FieldSpec } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { saveCostPlan, type CostPlanHandle } from "./costs.ts";
import type { CostModelSpec, CostUnit } from "./types.ts";

const volumes = [
    ["low", "Low"],
    ["expected", "Expected"],
    ["peak", "Peak"],
] as const;

/** Opens "Monthly volume". Saving changes planning assumptions only. */
export function openCostVolumes(
    studio: Studio,
    handle: CostPlanHandle,
): boolean {
    if (!handle.current()) return false;
    const values = handle.data.spec;
    const fields: FieldSpec[] = [
        ...volumes.map(([key, label]): FieldSpec => ({
            name: `monthly_tasks_${key}`,
            label: `${label} monthly attempts`,
            type: "number",
            value: values[`monthly_tasks_${key}`],
            min: 1,
            max: 1000000000,
            step: 1,
            required: true,
        })),
        {
            name: "amortization_months",
            label: "Spread setup costs over (months)",
            type: "number",
            value: values.amortization_months,
            min: 1,
            max: 60,
            step: 1,
            required: true,
        },
    ];
    return studio.openForm({
        title: "Monthly volume",
        description:
            "Planning assumptions. Saving does not start work or change a budget.",
        fields,
        submitLabel: "Save volumes",
        async onSubmit(v) {
            const low = v.monthly_tasks_low as number;
            const expected = v.monthly_tasks_expected as number;
            const peak = v.monthly_tasks_peak as number;
            if (low > expected || expected > peak)
                throw new Error(
                    "Put low, expected and peak volumes in increasing order.",
                );
            await saveCostPlan(studio, handle, { ...values, ...v });
        },
    });
}

const units: Record<CostUnit, string> = {
    setup: "USD over the setup horizon",
    monthly: "USD / month",
    per_task: "USD / attempted task",
};

/** Opens "Costs · {endpoint}". Blank amounts are saved as unknown, not zero. */
export function openModelCosts(
    studio: Studio,
    handle: CostPlanHandle,
    endpoint: string,
): boolean {
    if (!handle.current()) return false;
    const data = handle.data;
    const model = data.spec.models.find((m) => m.endpoint === endpoint);
    if (!model) return false;
    const fields: FieldSpec[] = [
        ...data.fields.map((f): FieldSpec => ({
            name: f.key,
            label: `${f.label} (${units[f.unit]})`,
            type: "number",
            value: (model[f.key] ?? null) as number | null,
            min: 0,
            max: 1000000000,
            step: "0.000001",
        })),
        {
            name: "inference_billing",
            label: "Model requests",
            value: model.inference_billing,
            required: true,
            options: [
                {
                    value: "request_charges",
                    label: "Add measured request charges",
                },
                {
                    value: "included_in_hosting",
                    label: "Already included in hosting",
                },
            ],
        },
        {
            name: "price_date",
            label: "Price date",
            type: "date",
            value: model.price_date,
            required: true,
        },
        {
            name: "reference",
            label: "Price reference and allocations",
            type: "textarea",
            rows: 2,
            value: model.reference,
            maxLength: 2000,
            required: true,
            hint: "Quote, billing record or internal estimate. Explain shared costs and any zeroes.",
        },
    ];
    return studio.openForm({
        title: `Costs · ${endpoint}`,
        description:
            "Blank means unknown. Enter 0 only for an included cost or no additional expense.",
        fields,
        submitLabel: "Save costs",
        async onSubmit(v) {
            const updated: CostModelSpec = { ...model, ...v };
            for (const f of data.fields) updated[f.key] = v[f.key] ?? null;
            await saveCostPlan(studio, handle, {
                ...data.spec,
                models: data.spec.models.map((m) =>
                    m.endpoint === endpoint ? updated : m,
                ),
            });
        },
    });
}
