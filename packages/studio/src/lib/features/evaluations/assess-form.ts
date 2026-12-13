import type { Studio } from "#lib/state/studio.svelte.ts";
import { matchingPolicies } from "./logic.ts";
import { openScorecard } from "./open.ts";
import { openNewPolicy } from "./policy-form.ts";
import type { EvaluationReport, Scorecard } from "./types.ts";

/**
 * Opens "Compare quality & cost" for a saved report, which scores it under saved cost
 * assumptions for the same models. Without such assumptions it opens the assumptions
 * form for the report's models instead.
 */
export function openAssessReport(
    studio: Studio,
    report: EvaluationReport,
): boolean {
    const policies = matchingPolicies(studio.policies, report);
    if (!policies.length) return openNewPolicy(studio, report);
    return studio.openForm({
        title: "Compare quality & cost",
        description:
            "Uses the saved report. It does not call models or deploy anything. A policy added after testing produces an exploratory scorecard only.",
        fields: [
            {
                name: "policy_id",
                label: "Cost assumptions",
                required: true,
                options: policies.map((p) => ({
                    value: String(p.id ?? ""),
                    label: String(p.content?.name ?? p.id ?? ""),
                })),
            },
        ],
        submitLabel: "Create scorecard",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            const card = await studio.post<Scorecard>(
                "/v1/decisions/scorecards",
                { ...values, report_id: report.id },
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            openScorecard(studio, {
                id: String(card.id ?? ""),
                name: card.content?.name,
            });
        },
    });
}
