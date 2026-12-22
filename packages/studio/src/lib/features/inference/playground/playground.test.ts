import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { fixedDestination, servingRun } from "../model-labels.ts";
import { inferenceModelOptions } from "../selection.ts";
import { newInferenceState, refreshInference } from "../state.ts";
import type { InferenceEndpoint } from "../types.ts";
import {
    allowNewInferenceRequest,
    checkInferenceRequest,
    inferenceBlocked,
    inferenceEndpoint,
    inferenceKeyField,
    inferenceMetrics,
    interruptedOf,
    partialOf,
    sendInference,
    stopInference,
    supportsStreaming,
} from "./playground.ts";
import {
    alias,
    aliasesOf,
    budget,
    chatCalls,
    chunk,
    endpoint,
} from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

const usagePaths = [
    "/v1/inference/endpoints",
    "/v1/inference/requests",
    "/v1/inference/aliases",
];

function connected(): Harness {
    const h = connectHarness(createHarness());
    h.studio.page = "inference";
    return h;
}

describe("inference playground", () => {
    it("never prices a split release from its baseline preview", () => {
        const lanes = {
            baseline: { endpoint: "first" },
            candidate: { endpoint: "second" },
        };
        expect(fixedDestination(undefined, "direct")).toBe("direct");
        expect(fixedDestination({ ...lanes, percent: 0 }, "first")).toBe(
            "first",
        );
        for (const percent of [10, 50]) {
            expect(
                fixedDestination({ ...lanes, percent }, "first"),
            ).toBeUndefined();
        }
        expect(fixedDestination({ ...lanes, percent: 100 }, "first")).toBe(
            "second",
        );
    });
    it("uses only the published session for pricing and preserves provider estimates", () => {
        const { studio } = connected();
        const id = "c".repeat(32);
        const name = "managed-" + id;
        const row = { id: "reply", model: "alias", endpoint: name };
        studio.managed.items = [
            { id, progress: { endpoint: { model: "other" } } },
        ];
        expect(servingRun(studio, row.endpoint)).toBeUndefined();
        expect(inferenceMetrics(row)).toContain("Token estimate Unknown");
        studio.managed.items = [
            { id, progress: { endpoint: { model: name } } },
        ];
        expect(servingRun(studio, row.model)).toBeUndefined();
        expect(servingRun(studio, row.endpoint)?.id).toBe(id);
        expect(inferenceMetrics(row, true)).toContain("Session pricing");
        expect(
            inferenceMetrics({ ...row, estimated_token_cost_usd: 0 }, true),
        ).toContain("Token estimate $0.000000");
    });
    it("never waits past a monthly limit or missing usage, even when concurrency can queue", async () => {
        const h = connected();
        const { studio } = h;
        const blocked = endpoint(
            "orders",
            {},
            {
                budget: budget({ pending: 2, can_dispatch: false }),
                funded_requests: 0,
                funding_limit: "workspace",
                monthly_available_usd: "0.099999",
            },
        );
        studio.inference.stream = false;
        studio.inference.model = "orders";
        studio.inference.draft = "Approved draft";
        studio.endpoints = [blocked];
        expect(inferenceBlocked(studio, blocked)).toContain("Workspace budget");
        await sendInference(studio);
        expect(studio.inference.draft).toBe("Approved draft");
        expect(chatCalls(h)).toHaveLength(0);
        expect(
            inferenceBlocked(studio, {
                ...blocked,
                funding_limit: "unavailable",
            }),
        ).toContain("verify monthly usage");
        expect(
            inferenceBlocked(studio, {
                ...blocked,
                budget: null,
                funding_limit: "unavailable",
            }),
        ).toContain("Request budget needs review");
    });
    it("test_partial_text_is_visible_and_stop_requires_review_before_a_new_attempt", async () => {
        const h = connected();
        const { studio } = h;
        const orders = endpoint("orders", {}, { requests_remaining: 20 });
        let served: InferenceEndpoint = orders;
        let requestStatus = "pending";
        studio.endpoints = [orders];
        studio.inferenceAliases = aliasesOf();
        studio.inference.model = "orders";
        studio.inference.draft = "Approved synthetic prompt";
        h.route = async (path, options) => {
            if (path === "/v1/chat/completions") {
                const id = (options.headers as Record<string, string>)[
                    "Idempotency-Key"
                ];
                const body = new ReadableStream({
                    start(c) {
                        options.signal?.addEventListener("abort", () =>
                            c.error(new Error("aborted")),
                        );
                        c.enqueue(
                            new TextEncoder().encode(
                                `data: ${JSON.stringify(chunk(id, { content: "<img onerror=bad>partial" }))}\n\n`,
                            ),
                        );
                    },
                });
                return new Response(body, {
                    headers: {
                        "Content-Type": "text/event-stream",
                        "X-Faraday-Request-ID": id,
                    },
                });
            }
            if (path === "/v1/inference/endpoints")
                return h.response(200, [served]);
            if (path === "/v1/inference/aliases")
                return h.response(200, aliasesOf());
            if (path.startsWith("/v1/inference/requests/"))
                return h.response(200, {
                    id: studio.inference.requestId,
                    status: requestStatus,
                });
            return h.normal(path);
        };

        const pending = sendInference(studio);
        await vi.waitFor(() =>
            expect(partialOf(studio.inference)?.content).toBe(
                "<img onerror=bad>partial",
            ),
        );
        const sent = chatCalls(h);
        expect(sent).toHaveLength(1);
        expect(JSON.parse(String(sent[0].options.body)).stream).toBe(true);
        expect(sent[0].options.headers["X-Faraday-Queue-Seconds"]).toBe(
            undefined,
        );
        expect(studio.inference.pending).toBe(true);
        expect(studio.inference.messages).toHaveLength(0);

        stopInference(studio);
        await pending;
        expect(studio.inference.pending).toBe(false);
        const interrupted = interruptedOf(studio.inference);
        expect(interrupted).toMatchObject({
            content: "<img onerror=bad>partial",
            prompt: "Approved synthetic prompt",
            reviewed: false,
        });
        expect(studio.inference.error).toMatch(/Stream stopped/);
        expect(studio.inference.messages).toHaveLength(0);
        expect(inferenceBlocked(studio, inferenceEndpoint(studio))).toMatch(
            /Check the interrupted/,
        );
        await sendInference(studio);
        expect(chatCalls(h)).toHaveLength(1);

        served = { ...orders, pending: 1 };
        const first = await checkInferenceRequest(
            studio,
            studio.inference.requestId,
        );
        expect(first).toMatchObject({ missing: false, retry: false });
        expect(studio.endpoints[0].pending).toBe(1);
        requestStatus = "interrupted";
        served = orders;
        const second = await checkInferenceRequest(
            studio,
            studio.inference.requestId,
        );
        expect(second).toMatchObject({ missing: false, retry: true });
        expect(studio.endpoints[0].pending).toBe(0);

        allowNewInferenceRequest(studio);
        expect(interruptedOf(studio.inference)?.reviewed).toBe(true);
        expect(inferenceBlocked(studio, inferenceEndpoint(studio))).toBe("");
        expect(chatCalls(h)).toHaveLength(1);
        expect(studio.inference.draft).toBe("Approved synthetic prompt");
    });

    it("says a request this instance never recorded is missing only for the interrupted attempt", async () => {
        const h = connected();
        const { studio } = h;
        h.route = async (path) =>
            path.startsWith("/v1/inference/requests/")
                ? h.response(404, { detail: "Not found" })
                : h.normal(path);
        studio.inference.interrupted = {
            requestId: "lost",
            prompt: "p",
            content: "",
            reviewed: false,
        };
        expect(await checkInferenceRequest(studio, "lost")).toEqual({
            missing: true,
        });
        await expect(checkInferenceRequest(studio, "other")).rejects.toThrow(
            "Not found",
        );
    });

    it("test_answer_is_visible_during_slow_accounting_and_failed_reads_block_new_spend", async () => {
        const h = connected();
        const { studio } = h;
        const orders = endpoint("orders", {}, { requests_remaining: 5 });
        studio.endpoints = [orders];
        studio.inferenceAliases = aliasesOf();
        studio.inference.model = "orders";
        studio.inference.stream = false;
        studio.inference.draft = "Synthetic task";
        type Read = {
            path: string;
            resolve: (r: Response) => void;
            reject: (e: Error) => void;
        };
        let reads: Read[] = [];
        let writes = 0;
        h.route = (path, options) => {
            if (path === "/v1/chat/completions") {
                writes++;
                const id = (options.headers as Record<string, string>)[
                    "Idempotency-Key"
                ];
                return h.response(200, {
                    choices: [
                        {
                            message: {
                                role: "assistant",
                                content: "Completed answer",
                            },
                        },
                    ],
                    faraday: { id, status: "completed" },
                });
            }
            if (usagePaths.includes(path))
                return new Promise((resolve, reject) =>
                    reads.push({ path, resolve, reject }),
                );
            return h.normal(path);
        };
        const finish = (batch: Read[], remaining = 4) => {
            for (const r of batch)
                r.resolve(
                    h.response(
                        200,
                        r.path.endsWith("/endpoints")
                            ? [{ ...orders, requests_remaining: remaining }]
                            : r.path.endsWith("/aliases")
                              ? aliasesOf()
                              : [],
                    ),
                );
        };
        const api = vi.spyOn(studio, "api");

        const busy = endpoint(
            "orders",
            {},
            {
                pending: 1,
                budget: budget({
                    can_dispatch: false,
                    config: {
                        ...budget().config,
                        max_concurrency: 1,
                        reserve_per_request_usd: "0.01",
                    },
                    available_usd: "0.01",
                    pending: 1,
                }),
            },
        );
        expect(inferenceBlocked(studio, busy)).toBe("");
        busy.budget!.available_usd = "0.00";
        expect(inferenceBlocked(studio, busy)).toMatch(/Budget/);

        const sent = sendInference(studio);
        await vi.waitFor(() => expect(reads).toHaveLength(3));
        expect(studio.inference.messages.at(-1)?.content).toBe(
            "Completed answer",
        );
        expect(studio.inference.pending).toBe(false);
        expect(inferenceBlocked(studio, inferenceEndpoint(studio))).toMatch(
            /Updating usage/,
        );
        const chatOptions = api.mock.calls.find(
            ([path]) => path === "/v1/chat/completions",
        )?.[1];
        expect(chatOptions?.headers?.["X-Faraday-Queue-Seconds"]).toBe("15");
        expect(chatOptions?.timeoutMs).toBe(22000);

        studio.inference.draft = "Next task";
        await sendInference(studio);
        expect(writes).toBe(1);
        reads[0].reject(new Error("PRIVATE-RESPONSE"));
        finish(reads.slice(1));
        await sent;
        expect(studio.inference.messages.at(-1)?.content).toBe(
            "Completed answer",
        );
        expect(studio.inference.error).toBe("");
        expect(studio.inference.interrupted).toBeNull();
        expect(inferenceBlocked(studio, inferenceEndpoint(studio))).toMatch(
            /Refresh usage/,
        );
        expect(studio.inference.usageError).not.toContain("PRIVATE");
        await sendInference(studio);
        expect(writes).toBe(1);

        reads = [];
        const recover = refreshInference(studio);
        await vi.waitFor(() => expect(reads).toHaveLength(3));
        finish(reads);
        await recover;
        expect(inferenceBlocked(studio, inferenceEndpoint(studio))).toBe("");
        expect(studio.inference.draft).toBe("Next task");

        // Newer reads win, even when the old response arrives last.
        reads = [];
        const old = refreshInference(studio);
        await vi.waitFor(() => expect(reads).toHaveLength(3));
        const oldReads = reads;
        reads = [];
        const latest = refreshInference(studio);
        await vi.waitFor(() => expect(reads).toHaveLength(3));
        finish(reads, 3);
        await latest;
        finish(oldReads, 5);
        await old;
        expect(studio.endpoints[0].requests_remaining).toBe(3);

        // A late read from a disconnected workspace cannot restore its private state.
        reads = [];
        const disconnected = refreshInference(studio).catch(() => {});
        await vi.waitFor(() => expect(reads).toHaveLength(3));
        studio.epoch++;
        studio.inference = newInferenceState();
        studio.endpoints = [];
        finish(reads);
        await disconnected;
        expect(studio.endpoints).toEqual([]);
        expect(studio.inference.usageError).toBe("");
        expect(writes).toBe(1);
    });

    it("test_playground_scopes_an_unsaved_key_to_one_direct_request", async () => {
        vi.stubGlobal("isSecureContext", true);
        const h = connected();
        const { studio } = h;
        const input = { value: "one-request-fixture" };
        const direct = endpoint(
            "example-endpoint",
            {
                provider: "openai",
                base_url: "https://api.openai.com/v1",
                api_key_env: "OPENAI_API_KEY",
                limits: {
                    max_requests: 3,
                    max_concurrency: 1,
                    max_input_chars: 500,
                    max_output_tokens: 64,
                    timeout_seconds: 1,
                },
            },
            { credential_configured: false, requests_remaining: 3 },
        );
        studio.endpoints = [direct];
        studio.inferenceAliases = aliasesOf();
        Object.assign(studio.inference, {
            stream: false,
            model: "example-endpoint",
            draft: "synthetic prompt",
        });
        let count = 0;
        h.route = async (path, options) => {
            if (path === "/v1/inference/aliases")
                return h.response(200, aliasesOf());
            if (path !== "/v1/chat/completions") return h.normal(path);
            count++;
            const headers = options.headers as Record<string, string>;
            expect(headers["X-Faraday-Provider"]).toBe("openai");
            expect(headers["X-Faraday-Provider-Key"]).toBe(
                "one-request-fixture",
            );
            expect(input.value).toBe("");
            expect(String(options.body)).not.toMatch(/one-request-fixture/);
            return h.response(200, {
                choices: [{ message: { role: "assistant", content: "ok" } }],
                faraday: {},
            });
        };

        expect(supportsStreaming(direct)).toBe(false);
        expect(inferenceKeyField(studio, direct)).toBe("OpenAI");
        expect(
            inferenceKeyField(studio, {
                ...direct,
                alias: alias("named", direct),
            }),
        ).toBe("");
        expect(
            inferenceKeyField(studio, {
                ...direct,
                config: {
                    ...direct.config,
                    base_url: "https://example.invalid/v1",
                },
            }),
        ).toBe("");
        vi.stubGlobal("isSecureContext", false);
        expect(inferenceKeyField(studio, direct)).toBe("");
        vi.stubGlobal("isSecureContext", true);

        await sendInference(studio, input);
        expect(count).toBe(1);
        expect(input.value).toBe("");
        expect(studio.inference.messages[1].content).toBe("ok");
        expect(
            JSON.stringify({
                inference: studio.inference,
                endpoints: studio.endpoints,
                storage: [...h.storage],
            }),
        ).not.toMatch(/one-request-fixture/);

        studio.endpoints = [direct];
        studio.inference.usagePending = false;
        studio.inference.usageError = "";
        studio.inference.draft = "next";
        await sendInference(studio, input);
        expect(count).toBe(1);
        expect(h.studio.notice.message).toBe(
            "Enter your provider key for this reply.",
        );

        input.value = "has space";
        await sendInference(studio, input);
        expect(count).toBe(1);
        expect(h.studio.notice.message).toBe(
            "Turn streaming off and check the key for spaces.",
        );
    });

    it("test_real_send_uses_alias_and_reviewed_digest_without_retrying_stale_target", async () => {
        const h = connected();
        const { studio } = h;
        const target = endpoint("v1", { model: "weights-v1" });
        const record = alias("orders", target, { revision: 1 });
        studio.endpoints = [target];
        studio.inferenceAliases = aliasesOf([record]);
        h.route = async (path) => {
            if (path === "/v1/chat/completions")
                return h.response(409, { detail: "Refresh the model name" });
            if (path === "/v1/inference/endpoints")
                return h.response(200, [target]);
            if (path === "/v1/inference/aliases")
                return h.response(200, aliasesOf([record]));
            return h.normal(path);
        };
        Object.assign(studio.inference, {
            model: "orders",
            draft: "synthetic prompt",
            stream: false,
        });
        expect(inferenceEndpoint(studio)?.config.name).toBe("v1");
        expect(inferenceBlocked(studio, inferenceEndpoint(studio))).toBe("");

        await sendInference(studio);
        const sent = chatCalls(h);
        expect(sent).toHaveLength(1);
        expect(JSON.parse(String(sent[0].options.body)).model).toBe("orders");
        expect(sent[0].options.headers["X-Faraday-Alias-Digest"]).toBe(
            record.digest,
        );
        expect(studio.inference.error).toMatch(/Refresh/);
        expect(studio.inference.interrupted).toBeNull();
        expect(studio.inference.draft).toBe("synthetic prompt");
        expect(studio.inference.messages).toEqual([]);

        studio.inferenceAliases.items[0].blocker = "Paused";
        expect(inferenceBlocked(studio, inferenceEndpoint(studio))).toBe(
            "Paused",
        );
        await sendInference(studio);
        expect(chatCalls(h)).toHaveLength(1);
        expect(inferenceModelOptions(studio).names[0].label).toBe(
            "orders · Unavailable",
        );
    });

    it("chooses the first ready endpoint when no model is chosen", () => {
        const h = connected();
        h.studio.endpoints = [
            endpoint("off", {}, { enabled: false }),
            endpoint("ready"),
        ];
        expect(inferenceEndpoint(h.studio)?.config.name).toBe("ready");
        expect(h.studio.inference.model).toBe("ready");
    });

    it("does not offer streaming for SageMaker, Converse or a personal key", () => {
        vi.stubGlobal("isSecureContext", true);
        expect(supportsStreaming(endpoint("a"))).toBe(true);
        expect(
            supportsStreaming(endpoint("b", { aws: { service: "sagemaker" } })),
        ).toBe(false);
        expect(
            supportsStreaming(
                endpoint("c", {
                    aws: { service: "bedrock", bedrock_api: "converse" },
                }),
            ),
        ).toBe(false);
    });

    it("blocks a conversation over its limit without sending", async () => {
        const h = connected();
        const { studio } = h;
        studio.endpoints = [endpoint("orders")];
        studio.inferenceAliases = aliasesOf();
        Object.assign(studio.inference, {
            model: "orders",
            stream: false,
            draft: "x".repeat(1001),
        });
        await sendInference(studio);
        expect(chatCalls(h)).toHaveLength(0);
        expect(studio.inference.error).toBe(
            "This conversation has reached its limit. Start a new chat or shorten the message.",
        );
    });
});
