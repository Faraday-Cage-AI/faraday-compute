import { afterEach, describe, expect, it, vi } from "vitest";
import {
    MemberRequestError,
    memberClient,
    memberReadTimeout,
    memberWriteTimeout,
} from "./member.ts";

afterEach(() => {
    vi.restoreAllMocks();
});

function ok(body: unknown, status = 200): Response {
    return {
        ok: status >= 200 && status < 300,
        status,
        json: async () => {
            if (body === "malformed") throw Error("PRIVATE-BODY");
            return body;
        },
    } as unknown as Response;
}

describe("member client", () => {
    it("reads same-origin with the cookie session, no cache, no redirects and a 15 s timeout", async () => {
        const timeout = vi.spyOn(AbortSignal, "timeout");
        const send = vi.fn(async () => ok({ id: "grant" }));
        const result = await memberClient(send).read("/v1/session");
        expect(result).toEqual({ id: "grant" });
        expect(send).toHaveBeenCalledTimes(1);
        const [path, init] = send.mock.calls[0] as unknown as [
            string,
            RequestInit,
        ];
        expect(path).toBe("/v1/session");
        expect(init).toMatchObject({
            credentials: "same-origin",
            redirect: "error",
            cache: "no-store",
        });
        expect(init.method).toBeUndefined();
        expect(init.signal).toBeInstanceOf(AbortSignal);
        expect(timeout).toHaveBeenCalledWith(memberReadTimeout);
        expect(memberReadTimeout).toBe(15000);
    });

    it("posts JSON with the caller's headers and a 150 s timeout", async () => {
        const timeout = vi.spyOn(AbortSignal, "timeout");
        const send = vi.fn(async () => ok({ done: true }));
        await memberClient(send).post(
            "/v1/chat/completions",
            { model: "m" },
            { "X-Faraday-CSRF": "1" },
        );
        const [, init] = send.mock.calls[0] as unknown as [string, RequestInit];
        expect(init).toMatchObject({
            method: "POST",
            body: '{"model":"m"}',
            headers: { "X-Faraday-CSRF": "1" },
            credentials: "same-origin",
            redirect: "error",
            cache: "no-store",
        });
        expect(timeout).toHaveBeenCalledWith(memberWriteTimeout);
        expect(memberWriteTimeout).toBe(150000);
    });

    it("throws the HTTP status, and no status for transport or body failures", async () => {
        const failure = async (send: () => Promise<Response>) => {
            try {
                await memberClient(send).read("/v1/x");
            } catch (error) {
                return error as MemberRequestError;
            }
            throw new Error("Expected a failure");
        };
        const denied = await failure(async () =>
            ok({ detail: "PRIVATE" }, 403),
        );
        expect(denied).toBeInstanceOf(MemberRequestError);
        expect(denied.status).toBe(403);
        expect(denied.message).not.toContain("PRIVATE");
        const offline = await failure(async () => {
            throw Error("PRIVATE-NETWORK");
        });
        expect(offline.status).toBeUndefined();
        expect(offline.message).not.toContain("PRIVATE");
        const malformed = await failure(async () => ok("malformed"));
        expect(malformed.status).toBeUndefined();
        expect(malformed.message).not.toContain("PRIVATE");
    });

    it("sends each request once", async () => {
        const send = vi.fn(async () => ok({}, 502));
        await expect(
            memberClient(send).post("/v1/chat/completions", {}, {}),
        ).rejects.toMatchObject({ status: 502 });
        expect(send).toHaveBeenCalledTimes(1);
    });
});
