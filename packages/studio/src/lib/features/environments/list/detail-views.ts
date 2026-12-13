import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Environments page views: the CLI help. */
export const environmentListDetailViews: DetailViewRegistry = {
    "environment-cli": () => import("./cli-view.svelte"),
};
