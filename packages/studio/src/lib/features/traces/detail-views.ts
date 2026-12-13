import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";
import { traceRecordDetailViews } from "./detail/detail-views.ts";
import { traceInboxDetailViews } from "./inbox/detail-views.ts";

/** Trace inbox detail views by `Detail.view` name. Names must be unique across features. */
export const traceDetailViews: DetailViewRegistry = {
    "trace-credential": () => import("./credentials/credential-view.svelte"),
    "trace-credential-issued": () =>
        import("./credentials/issued-credential-view.svelte"),
    "trace-connection": () => import("./credentials/connection-view.svelte"),
    "trace-linked-guide": () => import("./guides/linked-guide-view.svelte"),
    "trace-otel-guide": () => import("./guides/otel-guide-view.svelte"),
    ...traceInboxDetailViews,
    ...traceRecordDetailViews,
};
