import { goto } from "$app/navigation";
import { resolve } from "$app/paths";
import {
    refreshInference,
    resetInferenceConversation,
} from "#lib/features/inference/state.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { validateInventoryModel } from "./inventory.ts";
import { trainedModelReady } from "./status.ts";

export {
    canServeTrainedModel,
    modelServingLabel,
    modelServingLabels,
    trainedModelLease,
    trainedModelReady,
} from "./status.ts";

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
 * when it cannot take requests now, including when its lease has ended; sends no
 * inference request. Does nothing when the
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
    if (!trainedModelReady(model))
        throw new Error(
            "This model is not available for inference. Refresh its status.",
        );
    await refreshInference(studio);
    if (!current()) return;
    studio.inference.stream = false;
    resetInferenceConversation(studio, String(model.serving.model ?? ""));
    await goto(resolve("/(app)/inference"));
}
