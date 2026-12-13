import { short } from "#lib/format/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import {
    defaultInferenceModel,
    selectedInferenceEndpoint,
} from "../selection.ts";
import type { InferenceEndpoint } from "../types.ts";
import type { ChargeResult, RunnerState } from "./types.ts";

/** The endpoint behind the playground's model, choosing the default model when none is set. */
export function currentEndpoint(studio: Studio): InferenceEndpoint | undefined {
    const model =
        studio.inference.model || defaultInferenceModel(studio.endpoints);
    return model ? selectedInferenceEndpoint(studio, model) : undefined;
}

export const budgetPath = (name: string) =>
    `/v1/inference/budgets/${encodeURIComponent(name)}`;

export const requestPath = (id: string) =>
    `/v1/inference/requests/${encodeURIComponent(id)}`;

export const recoveryPath = (id: string) => `${requestPath(id)}/recovery`;

const explanations: Record<RunnerState, string> = {
    active: "The local runner is still active. Wait for it to finish, then refresh. Recovery is disabled while it owns this request.",
    inactive:
        "No local runner holds this request. Confirm that the original process has stopped before marking its outcome unknown. The provider may still have processed or billed it.",
    untracked:
        "This request has no usable runner tracking. Check the original process yourself before continuing. A missing lock is not proof that the request stopped.",
    unavailable:
        "Runner tracking could not be checked. Ask the operator to restore access, then refresh. No outcome or funds have changed.",
    not_pending:
        "This request already has a recorded outcome. Review its current evidence below.",
};

/** What the runner check means for recovering a request. */
export function runnerExplanation(state: string): string {
    return (
        explanations[state as RunnerState] ??
        "Runner status is unavailable. Refresh before continuing."
    );
}

export const recoveryKey = (id: string) => `inference-charge-recovery:${id}`;

/** Opens "Review unresolved request": a read-only runner check of a pending request. */
export function openChargeRecovery(
    studio: Studio,
    id: string,
    runId = "",
): void {
    studio.openDetail({
        key: recoveryKey(id),
        title: "Review unresolved request",
        label: "Request recovery",
        view: "inference-charge-recovery",
        params: runId ? { id, runId } : { id },
    });
}

/** Write results by request ID, kept for this connection only. */
export function chargeResults(studio: Studio): {
    items: Record<string, ChargeResult>;
} {
    return studio.connectionState("inference.chargeResults", () => ({
        items: {} as Record<string, ChargeResult>,
    }));
}

const resultTitles: Record<ChargeResult["outcome"], (id: string) => string[]> =
    {
        unknown: () => ["Outcome marked unknown", "Request recovery"],
        unconfirmed: () => [
            "Check the saved request",
            "Recovery update unconfirmed",
        ],
        recorded: (id) => [`Request ${short(id)}`, "Charge recorded"],
    };

/** Shows what a recovery or charge write returned, or that its outcome is unconfirmed. */
export function openChargeResult(
    studio: Studio,
    id: string,
    runId: string,
    result: ChargeResult,
): void {
    chargeResults(studio).items[id] = result;
    const [title, label] = resultTitles[result.outcome](id);
    studio.openDetail({
        key: `inference-charge-result:${id}`,
        title,
        label,
        view: "inference-charge-result",
        params: runId ? { id, runId } : { id },
    });
}
