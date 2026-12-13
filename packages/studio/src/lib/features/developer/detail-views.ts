import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Developer tools detail views by `Detail.view` name. Names must be unique across features. */
export const developerDetailViews: DetailViewRegistry = {
    "provider-configuration": () =>
        import("./provider-configuration-view.svelte"),
};
