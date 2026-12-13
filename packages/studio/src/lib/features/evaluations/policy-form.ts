import { confirmation, slugField, type FieldSpec } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { policyBody } from "./logic.ts";
import { openPolicy, openScorecard } from "./open.ts";
import type {
    DecisionPolicy,
    EvaluationReport,
    ReportTarget,
    Scorecard,
} from "./types.ts";

const today = () => new Date().toISOString().slice(0, 10);

const defaultTargets: [string, ReportTarget][] = [
    ["frontier-api", {}],
    ["private-model", {}],
];

const costFields: [string, string, number][] = [
    ["retry_factor", "Attempts per task", 1],
    ["scoring_usd_per_attempt", "Scoring cost per attempt ($)", 0],
    ["gpu_hourly_usd", "GPU price per hour ($)", 0],
    ["gpu_count", "GPUs", 0],
    ["provisioned_hours_per_month", "Provisioned hours / month", 0],
    ["productive_hours_per_month", "Productive hours / month", 0],
    ["other_monthly_usd", "Other operations / month ($)", 0],
    ["training_usd", "Training cost ($)", 0],
    ["amortization_tasks", "Tasks sharing training cost", 10000],
    ["review_minutes_baseline", "Review minutes without lessons", 0],
    ["review_minutes_with_lessons", "Review minutes with lessons", 0],
    ["reviewer_hourly_usd", "Reviewer hourly rate ($)", 0],
];

/** The assumptions form fields, one block per model of `targets`. */
export function policyFields(
    targets: readonly [string, ReportTarget][],
): FieldSpec[] {
    const fields: FieldSpec[] = [
        slugField("name", "Comparison name"),
        {
            name: "price_date",
            label: "Price date",
            type: "date",
            value: today(),
            required: true,
        },
        {
            name: "price_source",
            label: "Price source",
            placeholder: "Provider price page or your compute quote",
            required: true,
        },
        {
            name: "monthly_tasks",
            label: "Tasks per month",
            type: "number",
            value: 10000,
            min: 1,
            required: true,
        },
        {
            name: "min_score",
            label: "Minimum pass rate",
            type: "number",
            value: 0.9,
            min: 0,
            max: 1,
            step: 0.01,
            required: true,
        },
        {
            name: "min_samples",
            label: "Minimum test cases",
            type: "number",
            value: 30,
            min: 1,
            required: true,
        },
    ];
    targets.forEach(([target, details], i) => {
        const prefix = `Model ${i + 1}`;
        fields.push(
            slugField(`m${i}.target`, `${prefix} · target name`, target),
            {
                name: `m${i}.model`,
                label: `${prefix} · model ID`,
                value: details.model ?? "",
                required: true,
            },
            {
                name: `m${i}.model_revision`,
                label: `${prefix} · exact version`,
                value: details.model_revision ?? "",
                required: true,
            },
            {
                name: `m${i}.category`,
                label: `${prefix} · type`,
                options: [
                    { value: "frontier_api", label: "Frontier API" },
                    { value: "open_base", label: "Open base model" },
                    { value: "tuned_model", label: "Tuned model" },
                ],
                value: i ? "open_base" : "frontier_api",
                required: true,
            },
        );
        for (const [key, label] of [
            ["input_usd_per_million", "Input price / 1M tokens ($)"],
            ["output_usd_per_million", "Output price / 1M tokens ($)"],
        ])
            fields.push({
                name: `m${i}.${key}`,
                label: `${prefix} · ${label}`,
                type: "number",
                min: 0,
                step: "any",
                required: true,
                hint: "Enter 0 for dedicated compute, then add its costs below.",
            });
        for (const [key, label, value] of costFields)
            fields.push({
                name: `m${i}.${key}`,
                label: `${prefix} · ${label}`,
                type: "number",
                min:
                    key === "amortization_tasks" || key === "retry_factor"
                        ? 1
                        : 0,
                step: "any",
                value,
                advanced: true,
            });
    });
    fields.push(
        {
            name: "max_p95_ms",
            label: "p95 latency limit (ms)",
            type: "number",
            min: 1,
            advanced: true,
        },
        {
            name: "max_usd_per_success",
            label: "Cost limit per success ($)",
            type: "number",
            min: 0,
            step: "any",
            advanced: true,
        },
        confirmation(
            "I reviewed the cost inputs, including compute, retries and review time.",
        ),
    );
    return fields;
}

/**
 * Opens "Set comparison assumptions". With a report, the models come from its targets
 * and saving also creates the report's scorecard and opens it; otherwise it opens the
 * saved assumptions.
 */
export function openNewPolicy(
    studio: Studio,
    report: EvaluationReport | null = null,
): boolean {
    const targets = report
        ? Object.entries(report.targets ?? {})
        : defaultTargets;
    return studio.openForm({
        title: "Set comparison assumptions",
        description:
            "Save quality thresholds and costs before the final test. Unknown prices must be filled in; zero means you explicitly expect no charge.",
        fields: policyFields(targets),
        submitLabel: "Save assumptions",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            const policy = await studio.post<DecisionPolicy>(
                "/v1/decisions/policies",
                policyBody(values, targets.length),
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            const policyId = String(policy.id ?? "");
            if (report) {
                const card = await studio.post<Scorecard>(
                    "/v1/decisions/scorecards",
                    { report_id: report.id, policy_id: policyId },
                );
                await studio.refresh();
                if (studio.epoch !== epoch) return;
                openScorecard(studio, {
                    id: String(card.id ?? ""),
                    name: card.content?.name,
                });
                return;
            }
            openPolicy(studio, { id: policyId, name: policy.content?.name });
            studio.notify(
                "Assumptions saved. Bind this policy when running the comparison.",
            );
        },
    });
}
