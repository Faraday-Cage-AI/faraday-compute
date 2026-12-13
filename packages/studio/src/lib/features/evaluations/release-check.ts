import { plansOf } from "#lib/features/plans/plan-fields.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { planOptions, releaseCheckQuery } from "./logic.ts";
import type { ReleaseCheck } from "./types.ts";

/** The latest release check result, so its view need not read it again. */
export function releaseCheckResults(studio: Studio) {
    return studio.connectionState("evaluations.releaseCheck", () => ({
        query: "",
        result: null as ReleaseCheck | null,
    }));
}

/** Reads the release check for the plans in `params`. */
export function readReleaseCheck(
    studio: Studio,
    params: Record<string, unknown>,
): Promise<ReleaseCheck> {
    return studio.api<ReleaseCheck>(
        `/v1/release-check?${releaseCheckQuery(params)}`,
    );
}

/** Opens the release check result for these plans. */
export function openReleaseCheckResult(
    studio: Studio,
    params: Record<string, string>,
): void {
    studio.openDetail({
        key: "release-check",
        title: "Release check",
        label: "Readiness and evaluation",
        view: "release-check",
        params,
    });
}

/**
 * Opens "Check release eligibility", which reads evaluation results and live model
 * readiness. It never changes production traffic. Needs a serving plan and an
 * evaluation plan.
 */
export function openReleaseCheck(studio: Studio): boolean {
    const models = plansOf(studio.plans, "model");
    const evaluations = plansOf(studio.plans, "evaluation");
    if (!models.length || !evaluations.length) {
        studio.notify(
            "Create a serving plan and its evaluation before checking release eligibility.",
        );
        return false;
    }
    return studio.openForm({
        title: "Check release eligibility",
        description:
            "Collects evaluation results and reads live model readiness. Does not change production traffic.",
        fields: [
            {
                name: "model_id",
                label: "Model plan",
                required: true,
                options: planOptions(models),
            },
            {
                name: "evaluation_id",
                label: "Evaluation plan",
                required: true,
                options: planOptions(evaluations),
            },
            {
                name: "baseline_id",
                label: "Baseline evaluation",
                options: [
                    { value: "", label: "No baseline" },
                    ...planOptions(evaluations),
                ],
            },
        ],
        submitLabel: "Check eligibility",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            const result = await readReleaseCheck(studio, values);
            if (studio.epoch !== epoch) return;
            const params: Record<string, string> = {};
            for (const key of ["model_id", "evaluation_id", "baseline_id"])
                if (values[key]) params[key] = String(values[key]);
            Object.assign(releaseCheckResults(studio), {
                query: releaseCheckQuery(params),
                result,
            });
            openReleaseCheckResult(studio, params);
        },
    });
}
