import type { Component } from "svelte";
import { dataDetailViews } from "#lib/features/data/detail-views.ts";
import { deploymentDetailViews } from "#lib/features/deployment/detail-views.ts";
import { developerDetailViews } from "#lib/features/developer/detail-views.ts";
import { environmentDetailViews } from "#lib/features/environments/detail-views.ts";
import { evaluationDetailViews } from "#lib/features/evaluations/detail-views.ts";
import { inferenceDetailViews } from "#lib/features/inference/detail-views.ts";
import { modelDetailViews } from "#lib/features/models/detail-views.ts";
import { planDetailViews } from "#lib/features/plans/detail-views.ts";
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
 *
 * Views that other features open, with their params and keys. The named feature registers
 * each one; until then the detail view says the record cannot be shown yet.
 * - plans: `plan` and `plan-training-inputs` { id }, keys "plan:<id>" and "plan-training-inputs:<id>"
 * - data: `artifact` { kind, id }, key "artifact:<kind>:<id>"
 * - reviews: `correction` and `capability` { id }; `compare-help` { capability? }
 * - evaluations: `report`, `load-test`, `scorecard` and `policy` { id }; `load-help`,
 *   `release-check` (opened from the Evaluations page)
 * - environments: `environment`, `environment-report` and `workflow-rules` { id };
 *   `workflow-costs` { id: run }; `comparison-request` { id: run, request };
 *   `paired-results` { id: run, baseline? }; `environment-preview`, `comparison-choice`
 *   and `environment-cli` (views opened by the environments feature itself)
 * - training: `learning-draft`, `managed-run` and `training-record` { id }
 * - models: `trained-model` { id }
 * - traces: `trace`, `trace-impact` and `trace-related` { id }; `trace-credential` { id };
 *   `trace-linked-guide`, `trace-otel-guide`, `trace-sdk-guide` and
 *   `trace-environment-preview` without params
 * - inference: `inference-request` { id, runId? }; `inference-budget` { name, runId? };
 *   `inference-alias` { name }; `inference-aws-plan` { name }; `inference-quickstart`,
 *   `inference-setup`, `inference-setups`, `inference-budgets`, `inference-aliases` and
 *   `inference-applications` without params (openers in `#lib/features/inference/open.ts`);
 *   `inference-charge-recovery` and `inference-charge-result` { id, runId? } (budgets track)
 * Other keys are "<view>:<id>", or the view name alone for views without a record.
 *
 * The opener sets the first title and label from what it has, such as the name in a list
 * row. Where an opener lacks the record's name it uses these, and the view calls
 * `studio.retitleDetail` once the record loads:
 * - `report`: "Comparison <first ten characters of the id>", label "Evaluation report"
 * - `environment`: "Workflow environment", label "Workflow environment"
 * - `learning-draft`: "Learning draft", label "Learning draft"
 * - `trace`: "Trace", label "Trace review"
 * - `scorecard`: "Scorecard"; `policy`: "Cost assumptions"
 * - `trace-impact`: "Where this trace is used", label "Source permissions"
 * - `managed-run`: "Training run", or "Inference session" for a served run, label
 *   "Training run"
 * - `training-record`: "Recorded cloud run", label "Recorded cloud run"
 * - `trained-model`: "Trained model", label "Trained model"
 * - `artifact`: "Artifact", label "Dataset" or "Source snapshot" by kind
 */
export const detailViews: DetailViewRegistry = mergeDetailViews([
    dataDetailViews,
    deploymentDetailViews,
    developerDetailViews,
    environmentDetailViews,
    evaluationDetailViews,
    inferenceDetailViews,
    modelDetailViews,
    planDetailViews,
    reviewDetailViews,
    traceDetailViews,
    trainingDetailViews,
]);
