import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Training detail views by `Detail.view` name. Names must be unique across features. */
export const trainingDetailViews: DetailViewRegistry = {
    "learning-draft": () => import("./learning-draft-view.svelte"),
    "managed-run": () => import("./managed-run-view.svelte"),
    "training-record": () => import("./training-record-view.svelte"),
};
