import type { Harness } from "#lib/test/studio-harness.ts";
import type {
    InferenceAlias,
    InferenceAliases,
    InferenceBudget,
    InferenceEndpoint,
    InferenceEndpointConfig,
    InferenceRequestRecord,
} from "../../types.ts";

/** A dispatchable budget. */
export function budget(extra: Partial<InferenceBudget> = {}): InferenceBudget {
    return {
        config: {
            name: "budget",
            project: "synthetic",
            max_usd: "10",
            reserve_per_request_usd: "0.10",
            max_concurrency: 2,
            approval_ref: "approval",
        },
        digest: "b".repeat(64),
        enabled: true,
        held_usd: "0",
        recorded_charges_usd: "0",
        available_usd: "9.5",
        over_limit_usd: "0",
        requests: 0,
        unknown_estimates: 0,
        review_required: 0,
        pending: 0,
        can_dispatch: true,
        ...extra,
    };
}

/** An enabled endpoint with a key, a budget and room for requests. */
export function endpoint(
    name: string,
    config: Partial<InferenceEndpointConfig> = {},
    extra: Partial<InferenceEndpoint> = {},
): InferenceEndpoint {
    return {
        config: {
            name,
            provider: "custom",
            model: "base-model",
            base_url: "https://model.example/v1",
            model_revision: "one",
            data_policy_ref: "Synthetic policy",
            limits: {
                max_requests: 20,
                max_concurrency: 1,
                max_input_chars: 1000,
                max_output_tokens: 64,
                timeout_seconds: 2,
            },
            ...config,
        },
        digest: "a".repeat(64),
        enabled: true,
        credential_configured: true,
        requests_remaining: 10,
        requests_used: 0,
        pending: 0,
        budget: budget(),
        ...extra,
    };
}

/** A model name pointing at `target`. */
export function alias(
    name: string,
    target: InferenceEndpoint,
    extra: Partial<InferenceAlias> = {},
): InferenceAlias {
    return {
        name,
        endpoint: target.config.name,
        revision: 2,
        enabled: true,
        digest: "c".repeat(64),
        endpoint_digest: target.digest,
        budget_digest: target.budget?.digest,
        blocker: null,
        target,
        ...extra,
    };
}

export const aliasesOf = (items: InferenceAlias[] = []): InferenceAliases => ({
    items,
    errors: [],
    next_cursor: null,
});

export function requestRecord(
    id: string,
    extra: Partial<InferenceRequestRecord> = {},
): InferenceRequestRecord {
    return {
        id,
        endpoint: "orders-v1",
        model: "orders-v1",
        status: "completed",
        streaming: false,
        elapsed_ms: 1250,
        usage: { prompt_tokens: 12, completion_tokens: 8, total_tokens: 20 },
        estimated_token_cost_usd: 0.000123,
        ...extra,
    };
}

export interface InferenceData {
    endpoints?: InferenceEndpoint[];
    aliases?: InferenceAliases;
    requests?: InferenceRequestRecord[];
}

/**
 * Loads `data` into the harness Studio and answers its usage reads with the same records,
 * read again on each request. `route` answers other paths first.
 */
export function useInferenceData(
    h: Harness,
    data: InferenceData,
    route?: (
        path: string,
        options: RequestInit,
    ) => Response | Promise<Response> | undefined,
): void {
    const { studio } = h;
    studio.endpoints = data.endpoints ?? [];
    studio.inferenceAliases = data.aliases ?? aliasesOf();
    studio.inferenceRequests = data.requests ?? [];
    h.route = async (path, options) => {
        const answer = route?.(path, options);
        if (answer) return answer;
        if (path === "/v1/inference/endpoints")
            return h.response(200, data.endpoints ?? []);
        if (path === "/v1/inference/aliases")
            return h.response(200, data.aliases ?? aliasesOf());
        if (path === "/v1/inference/requests")
            return h.response(200, data.requests ?? []);
        return h.normal(path);
    };
}

/** An event stream body for `values`, each as one `data:` event, cut every `split` bytes. */
export function eventStream(
    id: string,
    values: unknown[],
    split = 10000,
): Response {
    const bytes = new TextEncoder().encode(
        values
            .map(
                (v) =>
                    `data: ${typeof v === "string" ? v : JSON.stringify(v)}\n\n`,
            )
            .join(""),
    );
    return new Response(
        new ReadableStream({
            start(c) {
                for (let i = 0; i < bytes.length; i += split)
                    c.enqueue(bytes.slice(i, i + split));
                c.close();
            },
        }),
        {
            headers: {
                "Content-Type": "text/event-stream",
                "X-Faraday-Request-ID": id,
            },
        },
    );
}

/** One chat completion chunk. */
export const chunk = (
    id: string,
    delta: Record<string, unknown> = {},
    finish: string | null = null,
    extra: Record<string, unknown> = {},
    model = "orders",
) => ({
    id,
    model,
    object: "chat.completion.chunk",
    choices: [{ index: 0, delta, finish_reason: finish }],
    ...extra,
});

/** A completed streaming receipt. */
export const receipt = (id: string) => ({
    id,
    status: "completed",
    streaming: true,
    time_to_first_token_ms: 5,
    elapsed_ms: 50,
    usage: null,
});

/** The requests the harness sent to the chat completions route. */
export const chatCalls = (h: Harness) =>
    h.calls.filter((c) => c.path === "/v1/chat/completions");
