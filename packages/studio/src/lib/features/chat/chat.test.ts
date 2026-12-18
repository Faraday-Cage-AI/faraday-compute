import { describe, expect, it } from "vitest";
import { chatMessages, requestState } from "./chat.svelte.ts";
import { receiptLabel, usd } from "./format.ts";
import {
    chatHarness,
    completion,
    grant,
    memberSession,
    openChat,
    status,
} from "./testing/fixtures.ts";

const deferred = () => {
    let resolve!: (value: unknown) => void;
    const promise = new Promise((settle) => (resolve = settle));
    return { promise, resolve };
};

describe("opening the chat", () => {
    it("opens for an unexpired member session and shows the grant", async () => {
        const h = chatHarness();
        await h.chat.open();
        const { chat } = h;
        expect(chat.phase).toBe("open");
        expect(chat.email).toBe("member@example.com");
        expect(chat.model).toBe("support-assistant");
        expect(chat.policy).toBe(
            "$0.05 reserved per request · Recording metadata",
        );
        expect(chat.destination).toBe(
            "llama-8b · r3 · https://model.internal.example/v1 · policy-7 · 7 days retention",
        );
        expect(chat.expiry).toBe(
            `Access ends ${new Date("2026-12-31T12:00:00+00:00").toLocaleString()}`,
        );
        expect(chat.remaining).toBe("12 requests left");
        expect(chat.allowance).toBe("$4.50 available");
        expect(chat.blocked).toBe(false);
        expect(h.calls.map((call) => call.path)).toEqual([
            "/v1/session",
            "/v1/inference/credentials/self",
        ]);
        chat.model = "review-assistant";
        expect(chat.policy).toBe(
            "$0.20 reserved per request · Recording content",
        );
        expect(chat.destination).toBe(
            "llama-70b · r3 · https://model.internal.example/v1 · policy-7 · prompt · reply · 30 days retention",
        );
    });

    it("refuses an operator, a token session, an expired or malformed session", async () => {
        for (const session of [
            memberSession({ role: "operator" }),
            memberSession({ method: "token" }),
            memberSession({ expires_at: Math.floor(Date.now() / 1000) - 1 }),
            memberSession({ email: 7 }),
            {},
        ]) {
            const h = chatHarness();
            h.route = (call) =>
                call.path === "/v1/session" ? session : h.normal(call);
            await h.chat.open();
            expect(h.chat.phase).toBe("closed");
            expect(h.chat.message).toBe(chatMessages.noAccess);
            expect(h.calls).toHaveLength(1);
            expect(h.timers.size).toBe(0);
        }
    });

    it("says chat could not open when the session or grant read fails", async () => {
        for (const failing of [
            "/v1/session",
            "/v1/inference/credentials/self",
        ]) {
            const h = chatHarness();
            h.route = (call) =>
                call.path === failing ? status(401) : h.normal(call);
            await h.chat.open();
            expect(h.chat.phase).toBe("closed");
            expect(h.chat.message).toBe(chatMessages.unavailable);
            expect(h.chat.email).toBe("");
            expect(h.timers.size).toBe(0);
        }
        const h = chatHarness();
        h.route = (call) =>
            call.path === "/v1/inference/credentials/self"
                ? { id: "grant-1" }
                : h.normal(call);
        await h.chat.open();
        expect(h.chat.message).toBe(chatMessages.unavailable);
    });

    it("closes the chat when the session expires", async () => {
        const h = chatHarness();
        // Session expiry has second precision. Open 1 ms before the next second.
        h.now = 1_800_000_000_999;
        await openChat(h);
        h.chat.turns.push({
            key: "t",
            question: "q",
            model: "m",
            reply: "PRIVATE-REPLY",
            receipt: { id: "r" },
        });
        const [timer] = h.timers.values();
        expect(timer.delay).toBe(3_600_000 - 999);
        timer.fn();
        expect(h.chat.phase).toBe("closed");
        expect(h.chat.message).toBe(chatMessages.sessionEnded);
        expect(h.chat.turns).toEqual([]);
        expect(h.chat.input).toBe("");
        expect(h.chat.grant).toBeNull();
        expect(h.chat.email).toBe("");
    });

    it("caps a far session expiry at the largest timer delay", async () => {
        const h = chatHarness();
        h.route = (call) =>
            call.path === "/v1/session"
                ? memberSession({ expires_at: 4102444800 })
                : h.normal(call);
        await h.chat.open();
        expect([...h.timers.values()][0].delay).toBe(2147483647);
    });

    it("stays closed when the page hides during the opening reads", async () => {
        const h = chatHarness();
        const read = deferred();
        h.route = (call) =>
            call.path === "/v1/inference/credentials/self"
                ? read.promise
                : h.normal(call);
        const opening = h.chat.open();
        await Promise.resolve();
        h.chat.close(chatMessages.pageHidden);
        read.resolve(grant());
        await opening;
        expect(h.chat.phase).toBe("closed");
        expect(h.chat.message).toBe(chatMessages.pageHidden);
        expect(h.chat.grant).toBeNull();
        expect(h.timers.size).toBe(0);
    });
});

describe("sending a message", () => {
    it("posts only this message with the member headers and shows the turn", async () => {
        const h = await openChat(chatHarness(), "  Line one\nline two  ");
        await h.chat.send();
        const [post] = h.posts();
        expect(post.path).toBe("/v1/chat/completions");
        expect(post.headers).toEqual({
            "Content-Type": "application/json",
            "X-Faraday-CSRF": "1",
            "X-Faraday-Member": "grant-1",
            "X-Faraday-Queue-Seconds": "15",
            "Idempotency-Key": "request-1",
        });
        expect(post.body).toEqual({
            model: "support-assistant",
            messages: [{ role: "user", content: "  Line one\nline two  " }],
        });
        expect(h.chat.turns).toEqual([
            {
                key: "turn-1",
                question: "  Line one\nline two  ",
                model: "support-assistant",
                reply: "Hello from the model.",
                receipt: { id: "request-1", elapsed_ms: 840 },
            },
        ]);
        expect(h.chat.input).toBe("");
        expect(h.chat.status).toBe("");
        expect(h.chat.pending).toBe(false);
        expect(h.calls.map((call) => call.path)).toEqual([
            "/v1/session",
            "/v1/inference/credentials/self",
            "/v1/chat/completions",
            "/v1/inference/credentials/self",
        ]);
    });

    it("disables sending while pending and sends a second message with a new key", async () => {
        const h = await openChat(chatHarness());
        const reply = deferred();
        h.route = (call) =>
            call.method === "POST" ? reply.promise : h.normal(call);
        const sending = h.chat.send();
        expect(h.chat.pending).toBe(true);
        expect(h.chat.status).toBe(chatMessages.waiting);
        expect(h.chat.canSend).toBe(false);
        await h.chat.send();
        expect(h.posts()).toHaveLength(1);
        reply.resolve(completion("request-1"));
        await sending;
        h.route = h.normal;
        h.chat.input = "Next";
        await h.chat.send();
        expect(h.posts().map((p) => p.headers?.["Idempotency-Key"])).toEqual([
            "request-1",
            "request-2",
        ]);
        expect(h.chat.turns.map((turn) => turn.key)).toEqual([
            "turn-1",
            "turn-2",
        ]);
    });

    it("does not send an empty message or with a blocked grant", async () => {
        const h = await openChat(chatHarness(), "   ");
        expect(h.chat.canSend).toBe(false);
        await h.chat.send();
        for (const blocked of [
            grant({ status: "exhausted" }),
            grant({ available_usd: "0.04" }),
            grant({ contracts: [] }),
        ]) {
            const b = chatHarness();
            b.route = (call) =>
                call.path === "/v1/inference/credentials/self"
                    ? blocked
                    : b.normal(call);
            await openChat(b);
            expect(b.chat.blocked).toBe(true);
            expect(b.chat.canSend).toBe(false);
            await b.chat.send();
            expect(b.posts()).toHaveLength(0);
        }
        expect(h.posts()).toHaveLength(0);
    });

    it("treats a mismatched receipt id as an unknown outcome", async () => {
        const h = await openChat(chatHarness());
        h.route = (call) =>
            call.method === "POST"
                ? completion("someone-else")
                : h.normal(call);
        await h.chat.send();
        expect(h.chat.turns).toEqual([]);
        expect(h.chat.unknown).toBe("request-1");
        expect(h.chat.status).toBe(chatMessages.unknownOutcome);
        expect(h.chat.canSend).toBe(false);
        expect(h.chat.input).toBe("What is our refund policy?");
        expect(h.posts()).toHaveLength(1);
    });

    it("closes on 401 and 403 without reading the grant again", async () => {
        for (const code of [401, 403]) {
            const h = await openChat(chatHarness());
            h.route = (call) =>
                call.method === "POST" ? status(code) : h.normal(call);
            await h.chat.send();
            expect(h.chat.phase).toBe("closed");
            expect(h.chat.message).toBe(chatMessages.accessChanged);
            expect(h.chat.input).toBe("");
            expect(h.calls.at(-1)?.method).toBe("POST");
            expect(h.timers.size).toBe(0);
        }
    });

    it("explains busy and too long requests and keeps the message", async () => {
        for (const [code, message] of [
            [429, chatMessages.busy],
            [413, chatMessages.tooLong],
            [422, chatMessages.tooLong],
        ] as const) {
            const h = await openChat(chatHarness());
            h.route = (call) =>
                call.method === "POST" ? status(code) : h.normal(call);
            await h.chat.send();
            expect(h.chat.phase).toBe("open");
            expect(h.chat.status).toBe(message);
            expect(h.chat.unknown).toBeNull();
            expect(h.chat.input).toBe("What is our refund policy?");
            expect(h.chat.canSend).toBe(true);
            expect(h.posts()).toHaveLength(1);
        }
    });

    it("keeps the request id of other failures as unknown and never retries", async () => {
        for (const failure of [
            () => status(500),
            () => status(502),
            () => {
                throw new Error("offline");
            },
        ]) {
            const h = await openChat(chatHarness());
            h.route = (call) =>
                call.method === "POST" ? failure() : h.normal(call);
            await h.chat.send();
            expect(h.chat.unknown).toBe("request-1");
            expect(h.chat.status).toBe(chatMessages.unknownOutcome);
            expect(h.posts()).toHaveLength(1);
            expect(h.timers.size).toBe(1);
        }
    });

    it("closes when the grant changes or cannot be read after a send", async () => {
        const changed = await openChat(chatHarness());
        changed.route = (call) =>
            call.path === "/v1/inference/credentials/self"
                ? grant({ id: "grant-2" })
                : changed.normal(call);
        await changed.chat.send();
        expect(changed.chat.phase).toBe("closed");
        expect(changed.chat.message).toBe(chatMessages.unconfirmedAccess);
        expect(changed.chat.reference).toBe("request-1");
        expect(changed.chat.turns).toEqual([]);

        const failed = await openChat(chatHarness());
        failed.route = (call) =>
            call.path === "/v1/inference/credentials/self"
                ? status(503)
                : failed.normal(call);
        await failed.chat.send();
        expect(failed.chat.phase).toBe("closed");
        expect(failed.chat.message).toBe(chatMessages.unconfirmedAccess);
    });

    it("updates the allowance from the grant read after a send", async () => {
        const h = await openChat(chatHarness());
        h.route = (call) =>
            call.path === "/v1/inference/credentials/self"
                ? grant({ requests_remaining: 0, status: "exhausted" })
                : h.normal(call);
        await h.chat.send();
        expect(h.chat.remaining).toBe("0 requests left");
        expect(h.chat.blocked).toBe(true);
        expect(h.chat.phase).toBe("open");
    });

    it("drops a late reply after the chat closed", async () => {
        const h = await openChat(chatHarness());
        const reply = deferred();
        h.route = (call) =>
            call.method === "POST" ? reply.promise : h.normal(call);
        const sending = h.chat.send();
        h.chat.close(chatMessages.pageHidden);
        reply.resolve(completion("request-1", "PRIVATE-REPLY"));
        await sending;
        expect(h.chat.turns).toEqual([]);
        expect(h.chat.message).toBe(chatMessages.pageHidden);
        expect(h.calls.at(-1)?.method).toBe("POST");
    });

    it("clears the transcript, but not while a request is pending", async () => {
        const h = await openChat(chatHarness());
        await h.chat.send();
        expect(h.chat.turns).toHaveLength(1);
        h.chat.clear();
        expect(h.chat.turns).toEqual([]);
        h.chat.input = "Again";
        await h.chat.send();
        const reply = deferred();
        h.route = (call) =>
            call.method === "POST" ? reply.promise : h.normal(call);
        h.chat.input = "Third";
        const sending = h.chat.send();
        h.chat.clear();
        expect(h.chat.turns).toHaveLength(1);
        reply.resolve(completion("request-3"));
        await sending;
    });
});

describe("checking an unknown request", () => {
    async function unknownChat() {
        const h = await openChat(chatHarness());
        h.route = (call) =>
            call.method === "POST" ? status(504) : h.normal(call);
        await h.chat.send();
        expect(h.chat.unknown).toBe("request-1");
        return h;
    }

    it("reads the request once and keeps it unknown while running", async () => {
        const h = await unknownChat();
        h.route = (call) =>
            call.path === "/v1/inference/requests/request-1"
                ? { id: "request-1", status: "running" }
                : h.normal(call);
        await h.chat.check();
        expect(h.chat.status).toBe(requestState("running"));
        expect(h.chat.unknown).toBe("request-1");
        expect(h.chat.input).toBe("What is our refund policy?");
        expect(h.posts()).toHaveLength(1);
    });

    it("clears the unknown request once it completed or failed", async () => {
        for (const state of ["completed", "failed"]) {
            const h = await unknownChat();
            h.route = (call) =>
                call.path === "/v1/inference/requests/request-1"
                    ? { id: "request-1", status: state }
                    : h.normal(call);
            await h.chat.check();
            expect(h.chat.status).toBe(requestState(state));
            expect(h.chat.reference).toBe("request-1");
            expect(h.chat.unknown).toBeNull();
            expect(h.chat.input).toBe("");
            expect(h.calls.at(-1)?.path).toBe("/v1/inference/credentials/self");
            expect(h.posts()).toHaveLength(1);
        }
    });

    it("ignores a receipt for another request", async () => {
        const h = await unknownChat();
        const before = h.chat.status;
        h.route = (call) =>
            call.path.startsWith("/v1/inference/requests/")
                ? { id: "other", status: "completed" }
                : h.normal(call);
        await h.chat.check();
        expect(h.chat.status).toBe(before);
        expect(h.chat.unknown).toBe("request-1");
    });

    it("closes on denied access and explains an unavailable status", async () => {
        const denied = await unknownChat();
        denied.route = (call) =>
            call.path.startsWith("/v1/inference/requests/")
                ? status(403)
                : denied.normal(call);
        await denied.chat.check();
        expect(denied.chat.phase).toBe("closed");
        expect(denied.chat.message).toBe(chatMessages.accessChanged);

        const missing = await unknownChat();
        missing.route = (call) =>
            call.path.startsWith("/v1/inference/requests/")
                ? status(404)
                : missing.normal(call);
        await missing.chat.check();
        expect(missing.chat.status).toBe(chatMessages.statusUnavailable);
        expect(missing.chat.checkingRequest).toBe(false);
        expect(missing.chat.unknown).toBe("request-1");
    });
});

describe("formatting", () => {
    it("formats dollars and receipts", () => {
        expect(usd("0.05")).toBe("$0.05");
        expect(usd(0.000125)).toBe("$0.000125");
        expect(usd("1234.5")).toBe("$1,234.50");
        expect(receiptLabel({ id: "r", elapsed_ms: 0 })).toBe("0 ms · Receipt");
        expect(receiptLabel({ id: "r", elapsed_ms: null })).toBe("Receipt");
        expect(receiptLabel({ id: "r" })).toBe("Receipt");
    });
});
