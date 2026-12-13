import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Request metadata, client code and AWS access review. View names start with `inference-request`, `inference-quickstart` or `inference-aws`. */
export const playgroundDetailViews: DetailViewRegistry = {
    "inference-request": () => import("./request-view.svelte"),
    "inference-quickstart": () => import("./quickstart-view.svelte"),
    "inference-aws-plan": () => import("./aws-plan-view.svelte"),
};
