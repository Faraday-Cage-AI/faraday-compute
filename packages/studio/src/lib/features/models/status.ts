import { timestamp } from "#lib/format/index.ts";
import { supportsSavedServing } from "#lib/features/training/customer-compute.ts";
import type { ManagedCatalog } from "#lib/features/training/types.ts";
import type { TrainedModel } from "./types.ts";

/** Inference availability by `serving.state`. */
export const modelServingLabels: Readonly<Record<string, string>> = {
    serving: "Serving",
    not_serving: "Not serving",
    expired: "Serving ended",
    source_blocked: "Access blocked",
    controller_unavailable: "Compute offline",
    paused: "Paused",
    credentials_unavailable: "Credentials missing",
    budget_unavailable: "Budget unavailable",
    request_limit: "Request limit",
    busy: "Busy",
    unavailable: "Unavailable",
};

/** The model's inference status, "Unavailable" for an unknown state. */
export function modelServingLabel(
    model: Pick<TrainedModel, "serving">,
): string {
    const state = model.serving.state ?? "";
    return Object.hasOwn(modelServingLabels, state)
        ? modelServingLabels[state]
        : "Unavailable";
}

/** Separate inference sessions do not change the saved training export. */
export function canReuseExport(
    model: TrainedModel,
    catalog: ManagedCatalog | null,
): boolean {
    return Boolean(
        model.access.allowed &&
        model.phase === "stopped" &&
        model.evaluation?.gate_passed === true &&
        !model.serving_from &&
        model.kind === "causal-lm" &&
        supportsSavedServing(catalog),
    );
}

export function canRetryCapacity(
    model: TrainedModel,
    catalog: ManagedCatalog | null,
): boolean {
    return Boolean(
        model.capacity_retry &&
        model.phase === "failed" &&
        model.kind === "causal-lm" &&
        model.method === "sft" &&
        model.source.evidence_kind === "synthetic" &&
        model.access.allowed &&
        !model.evaluation &&
        !model.serving_from &&
        !model.serving_session &&
        !model.serving.session_id &&
        !model.serving.available &&
        catalog?.execution === "aws-sagemaker" &&
        !catalog.inference_budget_unavailable &&
        supportsSavedServing(catalog),
    );
}

export function canServeTrainedModel(
    model: TrainedModel,
    catalog: ManagedCatalog | null,
): boolean {
    return (
        !catalog?.inference_budget_unavailable &&
        canReuseExport(model, catalog) &&
        !model.serving_session &&
        !model.serving.session_id &&
        !model.serving.available
    );
}

/** Whether the model takes inference requests now: serving, with its lease not yet ended. */
export function trainedModelReady(
    model: Pick<TrainedModel, "serving">,
    now = Date.now(),
): boolean {
    const { available, expires_at, idle_expires_at } = model.serving;
    return (
        available &&
        (expires_at == null || expires_at * 1000 > now) &&
        (idle_expires_at == null || idle_expires_at * 1000 > now)
    );
}

/** When the serving lease ends, shown only while the model can take requests. */
export function trainedModelLease(
    model: Pick<TrainedModel, "serving">,
): string {
    const { available, expires_at } = model.serving;
    return available && expires_at
        ? timestamp(expires_at * 1000)
        : "Not serving";
}
