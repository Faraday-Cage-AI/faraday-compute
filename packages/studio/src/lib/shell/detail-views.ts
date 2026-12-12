import type { Component } from "svelte";
import { dataDetailViews } from "#lib/features/data/detail-views.ts";
import { deploymentDetailViews } from "#lib/features/deployment/detail-views.ts";
import { developerDetailViews } from "#lib/features/developer/detail-views.ts";
import { environmentDetailViews } from "#lib/features/environments/detail-views.ts";
import { evaluationDetailViews } from "#lib/features/evaluations/detail-views.ts";
import { inferenceDetailViews } from "#lib/features/inference/detail-views.ts";
import { modelDetailViews } from "#lib/features/models/detail-views.ts";
import { reviewDetailViews } from "#lib/features/reviews/detail-views.ts";
import { traceDetailViews } from "#lib/features/traces/detail-views.ts";
import { trainingDetailViews } from "#lib/features/training/detail-views.ts";
import type { Detail } from "#lib/state/types.ts";

/** What every detail view receives. */
export interface DetailViewProps {
    detail: Detail;
}

export type DetailViewLoader = () => Promise<{
    default: Component<DetailViewProps>;
}>;

/** Detail view bodies by `Detail.view` name. */
export type DetailViewRegistry = Record<string, DetailViewLoader>;

/** Joins feature registries. A view name may belong to one feature only. */
export function mergeDetailViews(
    registries: readonly DetailViewRegistry[],
): DetailViewRegistry {
    const merged: DetailViewRegistry = {};
    for (const views of registries) {
        for (const [name, loader] of Object.entries(views)) {
            if (Object.hasOwn(merged, name))
                throw new Error(`Detail view "${name}" is registered twice.`);
            merged[name] = loader;
        }
    }
    return merged;
}

/**
 * Every feature's detail views. Each loads on first use, so a page's views stay out of
 * the first download.
 */
export const detailViews: DetailViewRegistry = mergeDetailViews([
    dataDetailViews,
    deploymentDetailViews,
    developerDetailViews,
    environmentDetailViews,
    evaluationDetailViews,
    inferenceDetailViews,
    modelDetailViews,
    reviewDetailViews,
    traceDetailViews,
    trainingDetailViews,
]);
