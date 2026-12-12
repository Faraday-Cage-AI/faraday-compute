import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Reviews detail views by `Detail.view` name. Names must be unique across features. */
export const reviewDetailViews: DetailViewRegistry = {
    correction: () => import("./correction-view.svelte"),
    capability: () => import("./capability-view.svelte"),
    "compare-help": () => import("./compare-help-view.svelte"),
};
