import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** The environment view and its workflow add-ons (rules, costs). */
export const workflowDetailViews: DetailViewRegistry = {
    environment: () => import("./environment-view.svelte"),
    "workflow-rules": () => import("./rules-view.svelte"),
    "workflow-costs": () => import("./costs-view.svelte"),
};
