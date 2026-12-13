import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Endpoint setup and saved setups. View names start with `inference-setup`. */
export const setupDetailViews: DetailViewRegistry = {
    "inference-setup": () => import("./setup-view.svelte"),
    "inference-setups": () => import("./setups-view.svelte"),
    "inference-setup-review": () => import("./review-view.svelte"),
    "inference-setup-record": () => import("./record-view.svelte"),
    "inference-setup-history": () => import("./history-view.svelte"),
    "inference-setup-plan": () => import("./plan-view.svelte"),
};
