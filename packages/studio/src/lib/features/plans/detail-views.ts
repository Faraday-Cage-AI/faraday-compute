import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Plan detail views by `Detail.view` name. Names must be unique across features. */
export const planDetailViews: DetailViewRegistry = {
    plan: () => import("./plan-view.svelte"),
    "plan-training-inputs": () => import("./training-inputs-view.svelte"),
};
