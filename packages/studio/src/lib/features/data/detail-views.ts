import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Data detail views by `Detail.view` name. Names must be unique across features. */
export const dataDetailViews: DetailViewRegistry = {
    artifact: () => import("./artifact-view.svelte"),
};
