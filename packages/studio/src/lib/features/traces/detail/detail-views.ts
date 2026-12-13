import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** A trace and the views opened from it: impact, related work, environment preview. */
export const traceRecordDetailViews: DetailViewRegistry = {
    trace: () => import("./trace-view.svelte"),
    "trace-impact": () => import("./impact-view.svelte"),
    "trace-related": () => import("./related-view.svelte"),
    "trace-environment-preview": () => import("./environment-plan-view.svelte"),
};
