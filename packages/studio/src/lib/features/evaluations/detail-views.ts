import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Evaluations detail views by `Detail.view` name. Names must be unique across features. */
export const evaluationDetailViews: DetailViewRegistry = {
    report: () => import("./report-view.svelte"),
    "load-test": () => import("./load-test-view.svelte"),
    "load-help": () => import("./load-help-view.svelte"),
    policy: () => import("./policy-view.svelte"),
    scorecard: () => import("./scorecard-view.svelte"),
    "release-check": () => import("./release-check-view.svelte"),
};
