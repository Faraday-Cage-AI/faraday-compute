import { goto } from "$app/navigation";
import { resolve } from "$app/paths";
import { checkAwsReadiness } from "#lib/features/inference/playground/playground.ts";
import { selectedInferenceEndpoint } from "#lib/features/inference/selection.ts";
import {
    refreshInference,
    resetInferenceConversation,
} from "#lib/features/inference/state.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { modelName } from "./identity.ts";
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
    options?: { reviewEvaluation: boolean },
): void {
    studio.openDetail({
        key: `trained-model:${model.id}`,
        title: modelName(model),
        label: model.base_model || "Trained model",
        view: "trained-model",
        params: options?.reviewEvaluation
            ? { id: model.id, section: "evaluation-cost" }
            : { id: model.id },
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
    const chat = studio.inference;
    const name = String(model.serving.model ?? "");
    if (chat.pending)
        throw new Error("Finish the current inference request first.");
    chat.stream = false;
    resetInferenceConversation(studio, name);
    const endpoint = selectedInferenceEndpoint(studio, name);
    // A new lease can replace the worker behind the same model name.
    if (endpoint?.config.aws) delete chat.readiness[endpoint.config.name];
    await goto(resolve("/(app)/inference"));
    const active = () =>
        epoch === studio.epoch &&
        studio.connected &&
        studio.page === "inference" &&
        studio.inference === chat &&
        chat.view === "playground" &&
        chat.model === name;
    if (!active() || !name || !endpoint?.config.aws) return;
    try {
        await checkAwsReadiness(studio);
    } catch (error) {
        if (active()) throw error;
    }
}
