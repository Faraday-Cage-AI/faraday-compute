import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Comparison chooser, preview, report, request evidence and paired results. */
export const comparisonDetailViews: DetailViewRegistry = {
    "comparison-choice": () => import("./chooser-view.svelte"),
    "environment-preview": () => import("./preview-view.svelte"),
    "environment-report": () => import("./report-view.svelte"),
    "comparison-request": () => import("./request-view.svelte"),
    "paired-results": () => import("./paired-view.svelte"),
    "reply-review": () => import("./reply-review-view.svelte"),
};
