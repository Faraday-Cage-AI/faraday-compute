import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Models detail views by `Detail.view` name. Names must be unique across features. */
export const modelDetailViews: DetailViewRegistry = {
    "trained-model": () => import("./trained-model-view.svelte"),
    "compare-models": () => import("./compare-models.svelte"),
    "model-batch": () => import("./batch-view.svelte"),
};
