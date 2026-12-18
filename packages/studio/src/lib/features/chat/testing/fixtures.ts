import { MemberRequestError, type MemberClient } from "#lib/api/member.ts";
import type { Timers } from "#lib/polling/registry.ts";
import { Chat } from "../chat.svelte.ts";
import type { ChatContract, ChatGrant } from "../types.ts";

export function contract(overrides: Partial<ChatContract> = {}): ChatContract {
    return {
        endpoint: "support-assistant",
        model: "llama-8b",
        revision: "r3",
        destination: "https://model.internal.example/v1",
        data_policy_ref: "policy-7",
        recording: { mode: "metadata", fields: [], retention_days: 7 },
        reserve_per_request_usd: "0.05",
        ...overrides,
    };
}

export function grant(overrides: Partial<ChatGrant> = {}): ChatGrant {
    return {
        id: "grant-1",
        name: "chat-member",
        status: "active",
        expires_at: "2026-12-31T12:00:00+00:00",
        contracts: [
            contract(),
            contract({
                endpoint: "review-assistant",
                model: "llama-70b",
                recording: {
                    mode: "content",
                    fields: ["prompt", "reply"],
                    retention_days: 30,
                },
                reserve_per_request_usd: "0.2",
            }),
        ],
        max_input_chars: 500,
        requests_remaining: 12,
        available_usd: "4.5",
        ...overrides,
    };
}

export function memberSession(overrides: Record<string, unknown> = {}) {
    return {
        method: "cloudflare_access",
        email: "member@example.com",
        tenant: "synthetic",
        role: "member",
        expires_at: Math.floor(Date.now() / 1000) + 3600,
        ...overrides,
    };
}

export function completion(id: string, content = "Hello from the model.") {
    return {
        id: "chatcmpl-1",
        choices: [{ index: 0, message: { role: "assistant", content } }],
        faraday: { id, status: "completed", elapsed_ms: 840 },
    };
}

export interface ChatCall {
    method: "GET" | "POST";
    path: string;
    body?: unknown;
    headers?: Record<string, string>;
}

type Route = (call: ChatCall) => unknown;

/** Fails a request with an HTTP status, as the member client does. */
export const status = (code: number) => {
    throw new MemberRequestError(code);
};

/**
 * A Chat wired to a fake member client, recorded timers and predictable request ids.
 * `route` answers each call; return a value or throw (see `status`).
 */
export function chatHarness() {
    const calls: ChatCall[] = [];
    const timers = new Map<number, { fn: () => void; delay: number }>();
    let nextTimer = 0;
    let ids = 0;
    const fakeTimers: Timers = {
        setTimeout: (fn, delay) => {
            const id = ++nextTimer;
            timers.set(id, { fn, delay });
            return id;
        },
        clearTimeout: (id) => void timers.delete(id as number),
    };
    const normal: Route = (call) =>
        call.path === "/v1/session"
            ? memberSession({ expires_at: Math.floor(h.now / 1000) + 3600 })
            : call.path === "/v1/inference/credentials/self"
              ? grant()
              : call.path === "/v1/chat/completions"
                ? completion(String(call.headers?.["Idempotency-Key"]))
                : status(404);
    const h = {
        calls,
        timers,
        normal,
        route: normal,
        now: Date.now(),
        lastId: () => `request-${ids}`,
        posts: () => calls.filter((call) => call.method === "POST"),
        chat: undefined as unknown as Chat,
    };
    const answer = async (call: ChatCall) => {
        calls.push(call);
        return h.route(call);
    };
    const client: MemberClient = {
        read: async <T>(path: string) =>
            (await answer({ method: "GET", path })) as T,
        post: async <T>(
            path: string,
            body: unknown,
            headers: Record<string, string>,
        ) => (await answer({ method: "POST", path, body, headers })) as T,
    };
    h.chat = new Chat({
        client,
        timers: fakeTimers,
        now: () => h.now,
        uuid: () => `request-${++ids}`,
    });
    return h;
}

export type ChatHarness = ReturnType<typeof chatHarness>;

/** Opens the harness chat and types `message`. */
export async function openChat(
    h: ChatHarness,
    message = "What is our refund policy?",
) {
    await h.chat.open();
    h.chat.input = message;
    return h;
}
