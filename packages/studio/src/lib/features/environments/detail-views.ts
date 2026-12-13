import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";
import { comparisonDetailViews } from "./comparisons/detail-views.ts";
import { environmentListDetailViews } from "./list/detail-views.ts";
import { workflowDetailViews } from "./workflow/detail-views.ts";

/** Environments detail views by `Detail.view` name. Names must be unique across features. */
export const environmentDetailViews: DetailViewRegistry = {
    ...environmentListDetailViews,
    ...workflowDetailViews,
    ...comparisonDetailViews,
};
