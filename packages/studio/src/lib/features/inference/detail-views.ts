import {
    mergeDetailViews,
    type DetailViewRegistry,
} from "#lib/shell/detail-views.ts";
import { accessDetailViews } from "./access/detail-views.ts";
import { budgetDetailViews } from "./budgets/detail-views.ts";
import { playgroundDetailViews } from "./playground/detail-views.ts";
import { setupDetailViews } from "./setup/detail-views.ts";

/** Inference detail views by `Detail.view` name. Names must be unique across features. */
export const inferenceDetailViews: DetailViewRegistry = mergeDetailViews([
    playgroundDetailViews,
    setupDetailViews,
    budgetDetailViews,
    accessDetailViews,
]);
