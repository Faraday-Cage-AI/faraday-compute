import { goto } from "$app/navigation";
import { resolve } from "$app/paths";
import { timestamp } from "#lib/format/index.ts";
import {
    refreshInference,
    resetInferenceConversation,
} from "#lib/features/inference/state.ts";
import type { ManagedCatalog } from "#lib/features/training/types.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { validateInventoryModel } from "./inventory.ts";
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

/**
 * Whether the saved weights can be served again: source access allowed, training
 * stopped, evaluation passed, no active session, not itself a session, chat weights,
 * and connected SageMaker compute.
 */
export function canServeTrainedModel(
    model: TrainedModel,
    catalog: ManagedCatalog | null,
): boolean {
    return Boolean(
        model.access.allowed &&
        model.phase === "stopped" &&
        model.evaluation?.gate_passed &&
        !model.serving_session &&
        !model.serving_from &&
        model.kind === "causal-lm" &&
        catalog?.available &&
        catalog.execution === "aws-sagemaker",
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

/** Opens a trained model. Its title is the model name and its label the base model. */
export function openTrainedModel(
    studio: Studio,
    model: { id: string; name?: string; base_model?: string },
): void {
    studio.openDetail({
        key: `trained-model:${model.id}`,
        title: model.name || "Trained model",
        label: model.base_model || "Trained model",
        view: "trained-model",
        params: { id: model.id },
    });
}

/**
 * Opens the model in the Inference playground. Reads the model again first and rejects
 * when it cannot take requests now; sends no inference request. Does nothing when the
 * connection changed or another view opened meanwhile.
 */
export async function tryOwnedModel(studio: Studio, id: string): Promise<void> {
    const epoch = studio.epoch;
    const generation = studio.viewGeneration;
    const current = () =>
        epoch === studio.epoch &&
        generation === studio.viewGeneration &&
        studio.connected;
    if (studio.inference.pending)
        throw new Error("Finish the current inference request first.");
    const model = validateInventoryModel(
        await studio.api(`/v1/trained-models/${encodeURIComponent(id)}`),
    );
    if (!current()) return;
    if (!model.serving.available)
        throw new Error(
            "This model is not available for inference. Refresh its status.",
        );
    await refreshInference(studio);
    if (!current()) return;
    studio.inference.stream = false;
    resetInferenceConversation(studio, String(model.serving.model ?? ""));
    await goto(resolve("/(app)/inference"));
}
