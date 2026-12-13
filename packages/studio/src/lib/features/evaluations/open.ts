import type { Studio } from "#lib/state/studio.svelte.ts";

export { openReport } from "./open-report.ts";

/** Opens a recorded load test's results. */
export function openLoadTest(studio: Studio, id: string): void {
    studio.openDetail({
        key: `load-test:${id}`,
        title: "Load test results",
        label: id.slice(0, 10),
        view: "load-test",
        params: { id },
    });
}

/** Opens a saved quality and cost scorecard. */
export function openScorecard(
    studio: Studio,
    scorecard: { id: string; name?: string },
): void {
    studio.openDetail({
        key: `scorecard:${scorecard.id}`,
        title: scorecard.name || "Scorecard",
        label: "Quality & cost",
        view: "scorecard",
        params: { id: scorecard.id },
    });
}

/** Opens saved cost assumptions. */
export function openPolicy(
    studio: Studio,
    policy: { id: string; name?: string },
): void {
    studio.openDetail({
        key: `policy:${policy.id}`,
        title: policy.name || "Cost assumptions",
        label: "Saved cost assumptions",
        view: "policy",
        params: { id: policy.id },
    });
}
