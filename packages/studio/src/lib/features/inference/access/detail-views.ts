import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Model names, application access and teammate access. View names start with `inference-alias`, `inference-application` or `inference-access`. */
export const accessDetailViews: DetailViewRegistry = {
    "inference-aliases": () => import("./aliases-view.svelte"),
    "inference-alias": () => import("./alias-view.svelte"),
    "inference-alias-review": () => import("./alias-review-view.svelte"),
    "inference-alias-history": () => import("./alias-history-view.svelte"),
    "inference-alias-unconfirmed": () =>
        import("./alias-unconfirmed-view.svelte"),
    "inference-alias-endpoint-required": () =>
        import("./alias-endpoint-view.svelte"),
    "inference-applications": () => import("./applications-view.svelte"),
    "inference-application": () => import("./application-view.svelte"),
    "inference-access-review": () => import("./review-view.svelte"),
    "inference-access-issued": () => import("./issued-view.svelte"),
    "inference-access-prepare": () => import("./prepare-view.svelte"),
};
