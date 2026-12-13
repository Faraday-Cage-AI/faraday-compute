import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Trace inbox page views, such as the SDK guide. */
export const traceInboxDetailViews: DetailViewRegistry = {
    "trace-sdk-guide": () => import("../guides/sdk-guide-view.svelte"),
};
