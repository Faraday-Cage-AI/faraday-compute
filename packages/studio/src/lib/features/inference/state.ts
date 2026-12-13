import type { Studio } from "#lib/state/studio.svelte.ts";
import { refreshTraceData } from "#lib/features/traces/data.ts";
import type {
    InferenceAliases,
    InferenceEndpoint,
    InferenceRequestRecord,
    InferenceState,
} from "./types.ts";

export function newInferenceState(): InferenceState {
    return {
        view: "models",
        catalogQuery: "",
        model: "",
        messages: [],
        draft: "",
        pending: false,
        usagePending: false,
        usageError: "",
        readVersion: 0,
        stream: true,
        controller: null,
        partial: null,
        interrupted: null,
        stopRequested: false,
        error: "",
        requestId: "",
        sample: false,
        configuration: null,
        setupDraft: null,
        setupEditing: null,
        setupSave: null,
        setupRecord: null,
        readiness: {},
        checkingAws: "",
        accessPlan: null,
        aliasRecord: null,
        aliasDraft: null,
        aliasSaving: false,
        aliasHistory: [],
    };
}

/**
 * Starts a new playground conversation with `model`, the current model by default.
 * Does nothing while a request is in flight.
 */
export function resetInferenceConversation(
    studio: Studio,
    model: string = studio.inference.model,
): void {
    const chat = studio.inference;
    if (chat.pending) return;
    Object.assign(chat, {
        view: "playground",
        model,
        messages: [],
        draft: "",
        error: "",
        requestId: "",
        sample: false,
        partial: null,
        interrupted: null,
        stopRequested: false,
    });
}

/** Rereads endpoints, request history and aliases after a request changed usage. */
export async function refreshInference(studio: Studio): Promise<void> {
    const epoch = studio.epoch;
    const chat = studio.inference;
    const version = ++chat.readVersion;
    const current = () =>
        epoch === studio.epoch &&
        chat === studio.inference &&
        version === chat.readVersion;
    chat.usagePending = true;
    try {
        const [endpoints, inferenceRequests, inferenceAliases] =
            await Promise.all([
                studio.api<InferenceEndpoint[]>("/v1/inference/endpoints"),
                studio.api<InferenceRequestRecord[]>("/v1/inference/requests"),
                studio.api<InferenceAliases>("/v1/inference/aliases"),
            ]);
        if (!current()) return;
        studio.endpoints = endpoints;
        studio.inferenceRequests = inferenceRequests;
        studio.inferenceAliases = inferenceAliases;
        chat.usageError = "";
        // Telemetry is independent of the answer and request accounting.
        refreshTraceData(studio).catch(() => {});
    } catch (error) {
        if (current())
            chat.usageError =
                "Usage could not be updated. Refresh usage before sending another request.";
        throw error;
    } finally {
        if (current()) chat.usagePending = false;
    }
}
