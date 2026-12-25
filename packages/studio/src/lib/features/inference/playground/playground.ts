import { tick } from "svelte";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { fundingBlock } from "../funding.ts";
import { inferenceKeyProvider } from "../key-provider.ts";
import { openInferenceSetup } from "../open.ts";
import {
    defaultInferenceModel,
    selectedInferenceEndpoint,
} from "../selection.ts";
import { refreshInference, resetInferenceConversation } from "../state.ts";
import type {
    InferenceEndpoint,
    InferenceMessage,
    InferenceRequestRecord,
    InferenceState,
} from "../types.ts";
import { readInferenceStream } from "./stream.ts";

/** The reply text received so far while a request is in flight. */
export interface InferencePartial {
    content: string;
}

/** An attempt that did not finish in the browser. It blocks a new attempt until reviewed. */
export interface InferenceInterrupted {
    requestId: string;
    prompt: string;
    content: string;
    reviewed: boolean;
}

export interface AwsCheckStep {
    status: string;
    message?: string | null;
    [key: string]: unknown;
}

/** The result of `POST /v1/inference/endpoints/<name>/readiness`. Nothing is sent to the model. */
export interface AwsReadiness {
    state?: "configured" | "reachable" | "privately_verified" | string;
    ready_for_smoke_test?: boolean;
    identity?: AwsCheckStep;
    model_access?: AwsCheckStep;
    route?: AwsCheckStep;
    checked_at?: string;
    [key: string]: unknown;
}

export const partialOf = (chat: InferenceState) =>
    chat.partial as InferencePartial | null;
export const interruptedOf = (chat: InferenceState) =>
    chat.interrupted as InferenceInterrupted | null;
export const readinessOf = (chat: InferenceState, name: string) =>
    chat.readiness[name] as AwsReadiness | undefined;

export const samplePrompt =
    "Summarize this work order: Replace the worn belt on line 2. Parts arrive Friday. Keep the line stopped until maintenance clears it.";
export const sampleReply =
    "Line 2 is stopped pending a belt replacement. Parts arrive Friday. Maintenance must clear the line before it restarts.";
const codePrompt =
    "Explain this Python function and suggest one edge case to test:\n\ndef reorder_needed(on_hand, reserved, reorder_point):\n    return on_hand - reserved < reorder_point\n";

/** The default conversation limit when an endpoint reports none. */
export const defaultInputLimit = 16000;

/**
 * The endpoint behind the chosen model. When no model is chosen yet it chooses the
 * default one first, so call it from event handlers, not inside `$derived`.
 */
export function inferenceEndpoint(
    studio: Studio,
): InferenceEndpoint | undefined {
    const chat = studio.inference;
    if (!chat.model && studio.endpoints.length)
        chat.model = defaultInferenceModel(studio.endpoints);
    return selectedInferenceEndpoint(studio, chat.model);
}

/** Whether the endpoint can stream a reply in the playground. */
export function supportsStreaming(
    endpoint: InferenceEndpoint | undefined,
): boolean {
    const aws = endpoint?.config.aws;
    return (
        !(
            inferenceKeyProvider(endpoint) &&
            endpoint?.credential_configured === false
        ) &&
        aws?.service !== "sagemaker" &&
        aws?.bedrock_api !== "converse"
    );
}

/**
 * The provider whose personal key the composer offers for one direct request, or "".
 * Only for non-streaming requests while nothing is in flight.
 */
export function inferenceKeyField(
    studio: Studio,
    endpoint: InferenceEndpoint | undefined,
): string {
    const provider = inferenceKeyProvider(endpoint);
    if (!provider || studio.inference.pending || studio.inference.stream)
        return "";
    return provider;
}

/** Why the playground cannot send now, or "" when it can. */
export function inferenceBlocked(
    studio: Pick<Studio, "inference" | "inferenceAliases">,
    endpoint: InferenceEndpoint | undefined,
): string {
    const chat = studio.inference;
    if (!endpoint)
        return (
            studio.inferenceAliases?.items.find((a) => a.name === chat.model)
                ?.blocker || "Add an endpoint to send your first request."
        );
    if (endpoint.alias?.blocker) return endpoint.alias.blocker;
    const interrupted = interruptedOf(chat);
    if (interrupted && !interrupted.reviewed)
        return "Check the interrupted request before starting a new attempt.";
    if (chat.usagePending) return "Updating usage before the next request…";
    if (chat.usageError) return chat.usageError;
    if (!endpoint.enabled)
        return "This endpoint is disabled. Ask the operator to enable it.";
    if (
        endpoint.credential_configured === false &&
        !inferenceKeyProvider(endpoint)
    )
        return `Set ${endpoint.config.api_key_env} on the operator host and restart the server.`;
    const budget = endpoint.budget;
    if (!budget)
        return (
            fundingBlock(endpoint) ||
            "Set up a budget before sending a request."
        );
    if (!budget.enabled)
        return "This budget is paused. Review charges before resuming.";
    const monthly = fundingBlock(endpoint);
    if (monthly) return monthly;
    const canWait =
        !chat.stream &&
        budget.pending >= budget.config?.max_concurrency &&
        Number(budget.available_usd) >=
            Number(budget.config?.reserve_per_request_usd);
    if (!budget.can_dispatch && !canWait)
        return "Budget unavailable. Review held funds and shared requests in flight.";
    if (!endpoint.requests_remaining)
        return "Request allowance reached. Review usage with the operator.";
    if (
        chat.stream &&
        (endpoint.pending ?? 0) >=
            (endpoint.config.limits?.max_concurrency ?? Infinity)
    )
        return "A request is still in flight. Refresh to check its status.";
    if (endpoint.config.aws && chat.checkingAws === endpoint.config.name)
        return "Checking the AWS connection…";
    if (
        endpoint.config.aws &&
        !readinessOf(chat, endpoint.config.name)?.ready_for_smoke_test
    )
        return "Check the AWS connection and resolve any blocked checks before sending.";
    return "";
}

/** Focuses the message box once the playground has updated. */
export async function focusPrompt(): Promise<void> {
    if (typeof document === "undefined") return;
    await tick();
    document.getElementById("inference-prompt")?.focus({ preventScroll: true });
}

/** A personal key input. Its value is read once, sent with one request and cleared. */
export interface KeyInput {
    value: string;
    focus?: () => void;
}

interface ChatCompletion {
    choices: { message: InferenceMessage }[];
    faraday?: InferenceRequestRecord | null;
}

interface RequestFailure {
    message?: string;
    status?: number;
    notAccepted?: boolean;
}

/**
 * Sends the draft to the chosen model once, streaming when chosen. No automatic retries:
 * an attempt that may have reached the provider becomes `interrupted` and blocks the
 * next one until its record is checked. A personal key from `keyInput` is sent for this
 * request only and the input is cleared before sending. After the reply, usage is read
 * again; the next request stays blocked until that read succeeds.
 */
export async function sendInference(
    studio: Studio,
    keyInput?: KeyInput | null,
): Promise<void> {
    if (!studio.requireConnection() || studio.inference.pending) return;
    const chat = studio.inference;
    const endpoint = inferenceEndpoint(studio);
    const epoch = studio.epoch;
    if (endpoint && !supportsStreaming(endpoint)) chat.stream = false;
    const blocked = inferenceBlocked(studio, endpoint);
    if (blocked || !endpoint) {
        studio.notify(blocked, true);
        return;
    }
    const content = chat.draft;
    if (!content.trim()) return;
    const providerHeaders: Record<string, string> = {};
    if (inferenceKeyProvider(endpoint)) {
        const key = keyInput?.value || "";
        if (!key && endpoint.credential_configured === false) {
            studio.notify("Enter your provider key for this reply.", true);
            keyInput?.focus?.();
            return;
        }
        if (key && keyInput) {
            if (chat.stream || /[^!-~]|,/.test(key)) {
                studio.notify(
                    "Turn streaming off and check the key for spaces.",
                    true,
                );
                return;
            }
            providerHeaders["X-Faraday-Provider"] = String(
                endpoint.config.provider,
            );
            providerHeaders["X-Faraday-Provider-Key"] = key;
            keyInput.value = "";
        }
    }
    const messages = [
        ...chat.messages.map(({ role, content }) => ({ role, content })),
        { role: "user" as const, content },
    ];
    const limits = endpoint.config.limits;
    if (
        messages.length > 20 ||
        messages.reduce((n, m) => n + [...m.content].length, 0) >
            (limits?.max_input_chars ?? defaultInputLimit)
    ) {
        chat.error =
            "This conversation has reached its limit. Start a new chat or shorten the message.";
        return;
    }
    const stream = chat.stream;
    const model = chat.model;
    const requestId = crypto.randomUUID();
    const controller = new AbortController();
    chat.pending = true;
    chat.readVersion++; // Ignore metadata reads that began before this request.
    chat.error = "";
    chat.requestId = requestId;
    chat.partial = { content: "" } satisfies InferencePartial;
    chat.interrupted = null;
    chat.stopRequested = false;
    chat.controller = controller;
    const partial = chat.partial as InferencePartial;
    try {
        const result = await studio.api<Response | ChatCompletion>(
            "/v1/chat/completions",
            {
                method: "POST",
                raw: stream,
                signal: controller.signal,
                headers: {
                    "Idempotency-Key": requestId,
                    ...providerHeaders,
                    ...(!stream ? { "X-Faraday-Queue-Seconds": "15" } : {}),
                    ...(!stream &&
                    !endpoint.alias &&
                    model.startsWith("managed-")
                        ? { "X-Faraday-Batch-Window-Ms": "auto" }
                        : {}),
                    ...(endpoint.alias?.digest
                        ? { "X-Faraday-Alias-Digest": endpoint.alias.digest }
                        : {}),
                },
                timeoutMs:
                    ((limits?.timeout_seconds ?? 0) +
                        (stream ? 0 : 15) +
                        (endpoint.config.aws ? 65 : 5)) *
                    1000,
                body: JSON.stringify({
                    model,
                    messages,
                    stream,
                    ...(stream
                        ? { stream_options: { include_usage: true } }
                        : {}),
                }),
            },
        );
        if (epoch !== studio.epoch) return;
        let answer: InferenceMessage;
        let record: InferenceRequestRecord | null | undefined;
        if (stream) {
            const streamed = await readInferenceStream(
                result as Response,
                requestId,
                model,
                (text) => {
                    partial.content = text;
                },
                () => epoch === studio.epoch,
            );
            answer = streamed.message;
            record = streamed.record;
        } else {
            const completion = result as ChatCompletion;
            answer = completion.choices[0].message;
            record = completion.faraday;
        }
        if (epoch !== studio.epoch) return;
        chat.messages.push({ role: "user", content }, { ...answer, record });
        chat.draft = "";
    } catch (error) {
        if (epoch !== studio.epoch) return;
        const failure = (error ?? {}) as RequestFailure;
        chat.error = chat.stopRequested
            ? "Stream stopped. The provider may still finish or charge for this request. Check its outcome before another attempt."
            : String(failure.message ?? error);
        if (failure.notAccepted) {
            chat.requestId = "";
        } else if (
            chat.stopRequested ||
            !failure.status ||
            failure.status >= 500
        ) {
            chat.interrupted = {
                requestId,
                prompt: content,
                content: partial.content || "",
                reviewed: false,
            } satisfies InferenceInterrupted;
        }
    } finally {
        if (epoch === studio.epoch) {
            chat.pending = false;
            chat.controller = null;
            // Show a completed answer at once. Accounting reads can take much longer,
            // but the next billable request stays blocked until they succeed.
            chat.usagePending = true;
            try {
                await refreshInference(studio);
            } catch {
                // Usage recovery has its own status; never relabel a received answer.
            }
            if (epoch === studio.epoch && studio.page === "inference")
                void focusPrompt();
        }
    }
}

/** Closes the reply stream. The provider may still finish or charge for the request. */
export function stopInference(studio: Studio): void {
    const chat = studio.inference;
    if (!chat.pending) return;
    chat.stopRequested = true;
    chat.controller?.abort();
}

/** Marks the interrupted attempt as reviewed, so a new, separately charged one may start. */
export function allowNewInferenceRequest(studio: Studio): void {
    const interrupted = interruptedOf(studio.inference);
    if (!interrupted) return;
    interrupted.reviewed = true;
    studio.closeDetail();
    void focusPrompt();
}

/** Opens endpoint setup for a new endpoint, dropping any earlier setup choices. */
export function startInferenceSetup(studio: Studio): void {
    Object.assign(studio.inference, {
        setupDraft: null,
        setupEditing: null,
        setupSave: null,
    });
    openInferenceSetup(studio);
}

/** Shows a fixed sample conversation. No model is called. */
export function showInferenceSample(studio: Studio): void {
    if (studio.inference.pending) return;
    resetInferenceConversation(studio);
    studio.inference.sample = true;
}

/** Puts a starter prompt in the message box. */
export function useInferencePrompt(
    studio: Studio,
    kind: "work" | "code",
): void {
    studio.inference.draft = kind === "work" ? samplePrompt : codePrompt;
    void focusPrompt();
}

/** Only the registered endpoint name leaves Studio. No prompt or provider key. */
export function requestAwsReadiness(studio: Studio, name: string) {
    return studio.api<AwsReadiness>(
        `/v1/inference/endpoints/${encodeURIComponent(name)}/readiness`,
        { method: "POST", timeoutMs: 120000 },
    );
}

/**
 * Checks the chosen AWS endpoint's identity, model access and network route. Sends no
 * prompt and reserves no budget. A late result from an older connection is dropped.
 */
export async function checkAwsReadiness(studio: Studio): Promise<void> {
    const chat = studio.inference;
    const endpoint = inferenceEndpoint(studio);
    const epoch = studio.epoch;
    if (!endpoint?.config.aws || chat.checkingAws) return;
    const name = endpoint.config.name;
    chat.checkingAws = name;
    const current = () => epoch === studio.epoch && chat === studio.inference;
    try {
        const result = await requestAwsReadiness(studio, name);
        if (current()) chat.readiness[name] = result;
    } finally {
        if (current()) chat.checkingAws = "";
    }
}

export type RequestCheck =
    | { missing: true }
    | { missing: false; record: InferenceRequestRecord; retry: boolean };

/**
 * Reads a request's metadata and then usage, since a stop can race the final ledger
 * write. A request the interrupted attempt names but this instance has not recorded is
 * `missing`; `retry` is set when the interrupted attempt has settled.
 */
export async function checkInferenceRequest(
    studio: Studio,
    id: string,
): Promise<RequestCheck> {
    let record: InferenceRequestRecord;
    try {
        record = await studio.api<InferenceRequestRecord>(
            `/v1/inference/requests/${encodeURIComponent(id)}`,
        );
    } catch (error) {
        if (
            (error as RequestFailure)?.status !== 404 ||
            interruptedOf(studio.inference)?.requestId !== id
        )
            throw error;
        return { missing: true };
    }
    await refreshInference(studio);
    const interrupted = interruptedOf(studio.inference);
    return {
        missing: false,
        record,
        retry: interrupted?.requestId === id && record.status !== "pending",
    };
}

/** A token estimate in USD with six decimals, or "Unknown". */
export function inferenceCost(value: number | null | undefined): string {
    return value == null ? "Unknown" : `$${value.toFixed(6)}`;
}

/** Elapsed seconds with two decimals, or "Unknown". */
export function inferenceSeconds(ms: number | null | undefined): string {
    return ms == null ? "Unknown" : `${(ms / 1000).toFixed(2)} s`;
}

/** The timing, usage and cost lines shown under a reply or in a request record. */
export function inferenceMetrics(
    record: InferenceRequestRecord,
    managed = false,
): string[] {
    return [
        ...(record.streaming
            ? [
                  record.time_to_first_token_ms == null
                      ? "First text unknown"
                      : `First text ${inferenceSeconds(record.time_to_first_token_ms)}`,
              ]
            : []),
        record.elapsed_ms == null
            ? "Time unknown"
            : `${inferenceSeconds(record.elapsed_ms)} total`,
        record.usage == null
            ? "Usage unknown"
            : `${record.usage.prompt_tokens} in · ${record.usage.completion_tokens} out`,
        managed && record.estimated_token_cost_usd == null
            ? "Session pricing"
            : `Token estimate ${inferenceCost(record.estimated_token_cost_usd)}`,
    ];
}

/** The playground's latest ten request records for the chosen model. */
export function recentInferenceRequests(
    studio: Pick<Studio, "inferenceRequests" | "inference">,
    endpoint: InferenceEndpoint | undefined,
): InferenceRequestRecord[] {
    const config = endpoint?.config;
    return studio.inferenceRequests
        .filter(
            (r) =>
                !config ||
                (endpoint?.alias
                    ? r.model === studio.inference.model
                    : r.endpoint === config.name),
        )
        .slice(0, 10);
}
