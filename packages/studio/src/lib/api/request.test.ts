import { afterEach, describe, expect, it, vi } from "vitest";
import {
    createHarness,
    deferred,
    failure,
    response,
} from "#lib/test/studio-harness.ts";
import { ApiError, isRetryableRead, transportError } from "./errors.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const drainDetail =
    "Workspace is restarting. This request was not started. Try again shortly.";

describe("api requests", () => {
    it("sends the token, JSON headers and caller headers last in token mode", async () => {
        const h = createHarness();
        h.studio.token = "synthetic-token";
        h.route = async () => response(200, { ok: true });
        const result = await h.studio.api("/v1/example", {
            method: "POST",
            body: "{}",
            headers: { "Idempotency-Key": "key-1", "Content-Type": "text/csv" },
        });
        expect(result).toEqual({ ok: true });
        const [{ path, options }] = h.calls;
        expect(path).toBe("/v1/example");
        expect(options.method).toBe("POST");
        expect(options.body).toBe("{}");
        expect(options.headers).toEqual({
            Authorization: "Bearer synthetic-token",
            "Content-Type": "text/csv",
            "X-Requested-With": "XMLHttpRequest",
            "Idempotency-Key": "key-1",
        });
        expect(Object.keys(options.headers)).toEqual([
            "Authorization",
            "Content-Type",
            "X-Requested-With",
            "Idempotency-Key",
        ]);
        expect(options.cache).toBe("no-store");
        expect(options.credentials).toBe("same-origin");
        expect(options.redirect).toBe("error");
        expect(options.signal).toBeInstanceOf(AbortSignal);
    });

    it("loads an AWS refresh from one revision and never reuses it for the next request", async () => {
        const h = createHarness();
        h.session.method = "cognito";
        h.session.tenant = "snapshot";
        h.route = async (path) => {
            if (path === "/cloud/snapshot")
                return response(200, {
                    "/v1/plans": { status: 200, body: [] },
                    "/v1/data/workspace": {
                        status: 200,
                        body: { tenant: "snapshot", errors: [], artifacts: [] },
                    },
                });
            return h.normal(path);
        };
        await h.studio.start();
        expect(h.studio.workspace?.tenant).toBe("snapshot");
        expect(h.calls.some((c) => c.path === "/v1/plans")).toBe(false);
        await h.studio.api("/v1/plans");
        expect(h.calls.filter((c) => c.path === "/v1/plans")).toHaveLength(1);
    });

    it("keeps a different tenant's cloud snapshot out of Home", async () => {
        const h = createHarness();
        h.session.method = "cognito";
        h.route = async (path) =>
            path === "/cloud/snapshot"
                ? response(200, {
                      "/v1/data/workspace": {
                          status: 200,
                          body: { tenant: "other", errors: [], artifacts: [] },
                      },
                  })
                : h.normal(path);
        await h.studio.start();
        expect(h.studio.workspace).toBeNull();
        expect(h.studio.connectionIssue).toContain("Could not open");
        expect(h.calls.some((c) => c.path === "/v1/data/workspace")).toBe(
            false,
        );
    });

    it("clears a session revoked between sign-in and a cloud snapshot", async () => {
        const h = createHarness();
        h.session.method = "cognito";
        h.route = async (path) =>
            path === "/cloud/snapshot"
                ? Response.json({}, { status: 401 })
                : h.normal(path);
        await h.studio.start();
        expect(h.studio.session).toBeNull();
        expect(h.studio.workspace).toBeNull();
        expect(h.sessionTimers()).toHaveLength(0);
    });

    it("sends the CSRF header and no token in session mode", async () => {
        const h = createHarness();
        h.studio.session = h.session;
        await h.studio.api("/v1/plans");
        const [{ options }] = h.calls;
        expect(options.headers).toEqual({
            "Content-Type": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "X-Faraday-CSRF": "1",
        });
        expect("method" in options).toBe(false);
        expect("body" in options).toBe(false);
    });

    it("posts JSON, or no body when none is given", async () => {
        const h = createHarness();
        h.studio.token = "t";
        await h.studio.post("/v1/a", { name: "x" });
        await h.studio.post("/v1/b");
        expect(h.calls[0].options.body).toBe('{"name":"x"}');
        expect(h.calls[0].options.method).toBe("POST");
        expect("body" in h.calls[1].options).toBe(false);
    });

    it("refuses to send while disconnected", async () => {
        const h = createHarness();
        const error = await failure(h.studio.api("/v1/plans"));
        expect(error).toBeInstanceOf(ApiError);
        expect(error.message).toBe("Connect to this instance first.");
        expect(h.calls).toHaveLength(0);
    });

    it("combines the caller's signal with the timeout", async () => {
        const h = createHarness();
        h.studio.token = "t";
        const controller = new AbortController();
        await h.studio.api("/v1/plans", { signal: controller.signal });
        const signal = h.calls[0].options.signal as AbortSignal;
        expect(signal.aborted).toBe(false);
        controller.abort();
        expect(signal.aborted).toBe(true);
    });

    it("joins validation issues into labelled lines and keeps them as fields", async () => {
        const h = createHarness();
        h.studio.token = "t";
        const detail = [
            { loc: ["body", "learning_rate"], msg: "Too large", type: "x" },
            { loc: ["items", 0, "name"], msg: "Required" },
            { loc: [], msg: "Invalid" },
            { loc: [""], msg: "Blank" },
        ];
        h.route = async () => response(422, { detail });
        const error = await failure(h.studio.api("/v1/example"));
        expect(error.message).toBe(
            [
                "body → learning rate: Too large",
                "items → 1 → name: Required",
                "Configuration: Invalid",
                "Unknown: Blank",
            ].join("\n"),
        );
        expect(error.fields).toEqual(detail);
        expect(error.status).toBe(422);
        expect(error.retryableRead).toBe(false);
    });

    it("explains a rejected token", async () => {
        const h = createHarness();
        h.studio.token = "t";
        h.route = async () => response(401, { detail: "PRIVATE" });
        const error = await failure(h.studio.api("/v1/plans"));
        expect(error.message).toBe(
            "Token not accepted. Check the token for this instance.",
        );
        expect(error.status).toBe(401);
        expect(h.studio.token).toBe("t");
    });

    it("uses a string detail and keeps the request id, comparison admission and status", async () => {
        const h = createHarness();
        h.studio.token = "t";
        h.route = async () =>
            response(409, {
                detail: "Already exists",
                request_id: "req-1",
                comparison_admission: { allowed: false },
            });
        const error = await failure(h.studio.api("/v1/example"));
        expect(error.message).toBe("Already exists");
        expect(error.requestId).toBe("req-1");
        expect(error.comparisonAdmission).toEqual({ allowed: false });
        expect(error.status).toBe(409);
        expect(error.fields).toEqual([]);
        expect(error.notAccepted).toBe(false);
    });

    it("retries a rate-limited read only with a usable server delay", async () => {
        const h = createHarness();
        h.studio.token = "t";
        for (const wait of ["6", "601", "invalid", ""]) {
            h.route = async () =>
                response(429, {}, false, wait ? { "Retry-After": wait } : {});
            const read = await failure(h.studio.api("/v1/managed-runs"));
            expect(read.retryableRead).toBe(wait === "6");
            const write = await failure(
                h.studio.api("/v1/managed-runs", { method: "POST" }),
            );
            expect(write.retryableRead).toBe(false);
        }
    });

    it("falls back to the status when the error body is unreadable", async () => {
        const h = createHarness();
        h.studio.token = "t";
        h.route = async () => response(500, "malformed");
        const error = await failure(h.studio.api("/v1/plans"));
        expect(error.message).toBe("Request failed (500).");
        expect(error.retryableRead).toBe(true);
    });

    it("marks a write refused while the workspace restarts as not accepted", async () => {
        const h = createHarness();
        h.studio.session = h.session;
        h.route = async () =>
            response(503, { detail: drainDetail }, false, {
                "Retry-After": "5",
                "X-Faraday-Request-Accepted": "false",
            });
        const error = await failure(
            h.studio.post("/v1/managed-runs", { name: "x" }),
        );
        expect(error.message).toBe(drainDetail);
        expect(error.notAccepted).toBe(true);
        expect(error.retryableRead).toBe(false);
        expect(error.status).toBe(503);
        expect(h.studio.session).not.toBeNull();

        h.route = async () => response(503, {});
        const read = await failure(h.studio.api("/v1/plans"));
        expect(read.notAccepted).toBe(false);
        expect(read.retryableRead).toBe(true);
        expect(read.message).toBe("Request failed (503).");
    });

    it("ends the company session on 401 or a company 403", async () => {
        const h = createHarness();
        h.studio.session = h.session;
        h.route = async () => response(401, {});
        const ended = await failure(h.studio.api("/v1/plans"));
        expect(ended.message).toBe(
            "Your company session ended. Sign in again. No request was retried.",
        );
        expect(ended.status).toBeUndefined();
        expect(h.studio.session).toBeNull();
        expect(h.studio.sessionIssue).toBe(
            "Your company session ended. Sign in to return to your saved work.",
        );

        h.studio.session = h.session;
        h.route = async () => response(403, {}, true);
        const denied = await failure(h.studio.api("/v1/plans"));
        expect(denied.message).toBe(
            "Company access was not accepted. No request was retried.",
        );
        expect(h.studio.sessionIssue).toBe(
            "Company access was not accepted. Check access, then sign in again.",
        );
    });

    it("rejects a response that arrives after the connection changed", async () => {
        const h = createHarness();
        h.studio.token = "t";
        const late = deferred<Response>();
        h.route = () => late.wait();
        const request = h.studio.api("/v1/plans");
        h.studio.epoch++;
        late.resolve(response(200, []));
        const error = await failure(request);
        expect(error.message).toBe(
            "The connection changed. Reconnect to load this record.",
        );

        const body = deferred<unknown>();
        h.route = async () =>
            ({
                ok: true,
                status: 200,
                headers: { get: () => null },
                json: () => body.wait(),
            }) as unknown as Response;
        const reading = h.studio.api("/v1/plans");
        await vi.waitFor(() => expect(body.requested).toBe(true));
        h.studio.epoch++;
        body.resolve([]);
        expect((await failure(reading)).message).toBe(
            "The connection changed. Reconnect to load this record.",
        );
    });

    it("counts writes until they settle, whether they succeed or fail", async () => {
        const h = createHarness();
        h.studio.token = "t";
        const reply = deferred<Response>();
        h.route = () => reply.wait();
        const writing = h.studio.api("/v1/a", { method: "delete" });
        expect(h.studio.writes).toBe(1);
        reply.resolve(response(200, {}));
        await writing;
        expect(h.studio.writes).toBe(0);

        h.route = async () => response(500, {});
        const failing = h.studio.post("/v1/a", {});
        expect(h.studio.writes).toBe(1);
        await failure(failing);
        expect(h.studio.writes).toBe(0);

        h.route = async () => {
            throw new Error("offline");
        };
        await failure(h.studio.post("/v1/a", {}));
        expect(h.studio.writes).toBe(0);

        h.route = async () => response(200, {});
        const reading = h.studio.api("/v1/a");
        const head = h.studio.api("/v1/a", { method: "HEAD" });
        expect(h.studio.writes).toBe(0);
        await Promise.all([reading, head]);
    });

    it("returns the Response in raw mode and a Blob in blob mode", async () => {
        const h = createHarness();
        h.studio.token = "t";
        const raw = response(200, "malformed");
        h.route = async () => raw;
        expect(await h.studio.api("/v1/export", { raw: true })).toBe(raw);

        const file = new Blob(["a,b"]);
        h.route = async () =>
            ({
                ok: true,
                status: 200,
                headers: { get: () => null },
                blob: async () => file,
            }) as unknown as Response;
        expect(await h.studio.api("/v1/export", { blob: true })).toBe(file);
        expect("blob" in h.calls[1].options).toBe(false);
    });
});

describe("transportError", () => {
    it("distinguishes a failed read from a write with an unknown outcome", () => {
        const read = transportError(true);
        expect(read).toBeInstanceOf(ApiError);
        expect(read.message).toBe(
            "Could not reach this instance. Check the connection and try again.",
        );
        expect(read.retryableRead).toBe(true);
        const write = transportError(false);
        expect(write.message).toBe(
            "The request did not finish. Its outcome is unknown; refresh and inspect the record before retrying.",
        );
        expect(write.retryableRead).toBe(false);
        expect(isRetryableRead(read)).toBe(true);
        expect(isRetryableRead(write)).toBe(false);
        expect(isRetryableRead(new Error("x"))).toBe(false);
        expect(isRetryableRead(null)).toBe(false);
    });
});
