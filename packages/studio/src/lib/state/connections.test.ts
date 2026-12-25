import { afterEach, describe, expect, it, vi } from "vitest";
import type { ApiError } from "#lib/api/errors.ts";
import type { Workspace } from "#lib/features/data/types.ts";
import { refreshInference } from "#lib/features/inference/state.ts";
import { refreshTraceData } from "#lib/features/traces/data.ts";
import {
    createHarness,
    deferred,
    failure,
    response,
    until,
} from "#lib/test/studio-harness.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const reads = (options: { method?: string }) =>
    !options.method || options.method === "GET";

describe("company connections", () => {
    it("member goes to chat before any operator requests", async () => {
        const h = createHarness();
        const { studio } = h;
        h.route = async () => response(200, { ...h.session, role: "member" });
        await studio.connectCompanySession();
        expect(h.replaced).toEqual(["/studio/chat"]);
        expect(h.calls.map((call) => call.path)).toEqual(["/v1/session"]);
        expect(studio.session).toBeNull();
        expect(studio.workspace).toBeNull();
        expect(studio.checkingSession).toBe(false);
        expect(h.timers.size).toBe(0);
        expect(h.reloads).toBe(0);
    });

    it("session and workspace recover without replacing valid identity or writing", async () => {
        const h = createHarness();
        const { studio } = h;
        let probes = 0;
        let workspaceReads = 0;
        h.route = async (path) => {
            if (path === "/v1/session" && ++probes === 1)
                throw Error("offline");
            if (path === "/v1/data/workspace" && ++workspaceReads === 1)
                return response(503, {});
            return h.normal(path);
        };
        await studio.connectCompanySession();
        expect(studio.session).toBeNull();
        expect(studio.connectionIssue).toMatch(/temporarily unavailable/);
        expect(studio.sessionIssue).toBe("");
        expect(await h.tick()).toBe(2000);
        expect(studio.session?.email).toBe(h.session.email);
        expect(h.sessionTimers()).toHaveLength(1);
        expect(studio.workspace).toBeNull();
        expect(await h.tick()).toBe(5000);
        expect(studio.workspace?.tenant).toBe("synthetic");
        expect(studio.connectionIssue).toBe("");
        expect(studio.checkingSession).toBe(false);
        expect(h.readTimers()).toHaveLength(0);
        expect(probes).toBe(3);
        expect(h.sessionTimers()).toHaveLength(1);
        expect(h.calls.every(({ options }) => reads(options))).toBe(true);
        expect(
            h.calls.every(
                ({ options }) =>
                    options.redirect === "error" &&
                    options.cache === "no-store",
            ),
        ).toBe(true);
        expect(
            h.calls.every(
                ({ options }) => options.credentials === "same-origin",
            ),
        ).toBe(true);
        expect(
            h.calls.every(({ options }) => !options.headers.Authorization),
        ).toBe(true);
        expect(
            h.calls
                .filter((call) => call.path !== "/v1/session")
                .every(
                    (call) => call.options.headers["X-Faraday-CSRF"] === "1",
                ),
        ).toBe(true);
    });

    it.each(["/v1/session", "/v1/data/workspace"])(
        "respects a one-minute gateway wait at %s before recovering",
        async (path) => {
            const h = createHarness();
            let attempts = 0;
            h.route = (url) =>
                url === path && ++attempts === 1
                    ? response(502, "PRIVATE", false, { "Retry-After": "60" })
                    : h.normal(url);
            await h.studio.connectCompanySession();
            expect(h.studio.connectionIssue).toMatch(
                /Checking again in 60 seconds/,
            );
            expect(h.studio.connectionIssue).not.toMatch(/PRIVATE|submitted/);
            expect(h.readTimers()).toHaveLength(0);
            const waiting = [...h.timers].filter(([, t]) => t.delay === 60000);
            expect(waiting).toHaveLength(1);
            const [[id, timer]] = waiting;
            h.timers.delete(id);
            await timer.fn();
            expect(h.studio.workspace?.tenant).toBe("synthetic");
            expect(h.studio.connectionIssue).toBe("");
            expect(h.calls.every(({ options }) => reads(options))).toBe(true);
            expect(attempts).toBe(2);
        },
    );

    it("does not renew the wait indefinitely or retry after disconnect", async () => {
        const h = createHarness();
        h.route = () => response(503, {}, false, { "Retry-After": "60" });
        await h.studio.connectCompanySession();
        const [[id, timer]] = h.timers;
        h.timers.delete(id);
        await timer.fn();
        expect(h.timers.size).toBe(0);
        expect(h.studio.checkingSession).toBe(false);
        await h.studio.connectCompanySession();
        const [stale] = h.timers.values();
        h.studio.disconnect(false);
        await stale.fn();
        expect(h.timers.size).toBe(0);
        expect(h.calls).toHaveLength(3);
    });

    it.each([
        "",
        "-1",
        "NaN",
        "1, 2",
        "1.1",
        "1e1",
        "61",
        "3600",
        "9".repeat(5000),
    ])(
        "pauses instead of guessing at invalid or excessive gateway waits %#",
        async (value) => {
            const h = createHarness();
            h.route = () => response(502, {}, false, { "Retry-After": value });
            await h.studio.connectCompanySession();
            expect(h.timers.size).toBe(0);
            expect(h.studio.checkingSession).toBe(false);
            expect(h.studio.connectionIssue).toMatch(/Retry the connection/);
        },
    );

    it("recovery stops after bounded reads and explicit retry starts a new check", async () => {
        const h = createHarness();
        const { studio } = h;
        h.route = async () => response(502, { detail: "PRIVATE-GATEWAY" });
        await studio.connectCompanySession();
        const delays: number[] = [];
        while (h.readTimers().length) delays.push(await h.tick());
        expect(delays).toEqual([2000, 5000, 15000, 30000]);
        expect(h.calls).toHaveLength(5);
        expect(studio.checkingSession).toBe(false);
        expect(studio.sessionIssue).toBe("");
        expect(studio.connectionIssue).toMatch(/Retry the connection/);
        expect(studio.connectionIssue).not.toContain("PRIVATE");
        h.route = async (path) => h.normal(path);
        await studio.connectCompanySession();
        expect(studio.workspace?.tenant).toBe("synthetic");
        expect(h.readTimers()).toHaveLength(0);
    });

    it("disconnect cancels retry and late session cannot clobber a new connection", async () => {
        const h = createHarness();
        const { studio } = h;
        h.route = async () => {
            throw Error("offline");
        };
        await studio.connectCompanySession();
        const staleRetry = h.readTimers()[0][1].fn;
        studio.disconnect(false);
        const count = h.calls.length;
        expect(h.controllerAborts).toBe(1);
        await staleRetry();
        expect(h.calls).toHaveLength(count);
        expect(h.readTimers()).toHaveLength(0);

        const oldProbe = deferred<Response>();
        h.route = (path) =>
            path === "/v1/session" ? oldProbe.wait() : h.normal(path);
        const old = studio.connectCompanySession();
        studio.disconnect(false);
        const newProbe = deferred<Response>();
        h.route = (path) =>
            path === "/v1/session" ? newProbe.wait() : h.normal(path);
        const current = studio.connectCompanySession();
        oldProbe.resolve(response(200, h.session));
        await old;
        expect(studio.session).toBeNull();
        expect(studio.checkingSession).toBe(true);
        newProbe.resolve(response(200, h.session));
        await current;
        expect(studio.session?.email).toBe(h.session.email);
        expect(studio.checkingSession).toBe(false);
    });

    it("expiry during workspace load clears records and rejects late reads", async () => {
        const h = createHarness();
        const { studio } = h;
        const workspace = deferred<Response>();
        h.route = (path) =>
            path === "/v1/data/workspace" ? workspace.wait() : h.normal(path);
        const opening = studio.connectCompanySession();
        await until(() => workspace.requested);
        const expiry = h.sessionTimers()[0].fn;
        expiry();
        expect(studio.session).toBeNull();
        expect(studio.sessionIssue).toMatch(/session ended/);
        expect(h.reloads).toBe(1);
        expect(studio.reopeningSession).toBe(true);
        workspace.resolve(h.normal("/v1/data/workspace"));
        await opening;
        expect(studio.workspace).toBeNull();
        expect(studio.session).toBeNull();
        expect(studio.checkingSession).toBe(false);
        expect(h.readTimers()).toHaveLength(0);
    });

    it("session handoff is bounded and never redirects a write or open form", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.session = h.session;
        studio.workspace = { tenant: "private" } as Workspace;
        studio.expireSession(undefined, true);
        expect(h.reloads).toBe(1);
        expect(studio.workspace).toBeNull();
        expect(h.storage.size).toBe(1);
        expect([...h.storage.values()][0]).toMatch(/^\d+$/);
        studio.session = h.session;
        studio.expireSession(undefined, true);
        expect(h.reloads).toBe(1);
        expect(studio.reopeningSession).toBe(false);

        h.storage.clear();
        const closeForm = studio.trackForm();
        studio.session = h.session;
        studio.expireSession(undefined, true);
        expect(h.reloads).toBe(1);
        expect(h.storage.size).toBe(0);
        closeForm();
        studio.session = h.session;
        studio.inference.pending = true;
        studio.expireSession(undefined, true);
        expect(h.reloads).toBe(1);
        expect(studio.sessionIssue).toMatch(/during a request/);

        studio.session = h.session;
        h.route = async () => response(401, {}, true);
        await failure(studio.api("/v1/write", { method: "POST", body: "{}" }));
        expect(h.reloads).toBe(1);
        expect(studio.writes).toBe(0);
        expect(h.calls).toHaveLength(1);
        expect(studio.workspace).toBeNull();

        // A separate read failing while a write is outstanding must not navigate either.
        studio.session = h.session;
        const finish = deferred<Response>();
        h.route = async (path) =>
            path === "/v1/write" ? finish.wait() : response(401, {}, true);
        const writing = studio
            .api("/v1/write", { method: "POST", body: "{}" })
            .catch((error: unknown) => error);
        await failure(studio.api("/v1/read"));
        expect(h.reloads).toBe(1);
        finish.resolve(response(200, {}));
        await writing;
        expect(studio.writes).toBe(0);

        // Denied access and changed identity are never automatically handed off.
        studio.session = h.session;
        h.route = async () => response(403, {}, true);
        await studio.connectCompanySession();
        expect(h.reloads).toBe(1);
        studio.session = h.session;
        h.route = async () => response(200, { ...h.session, tenant: "other" });
        await studio.connectCompanySession();
        expect(h.reloads).toBe(1);

        h.online = false;
        studio.session = h.session;
        studio.expireSession(undefined, true);
        expect(h.reloads).toBe(1);
        expect(studio.reopeningSession).toBe(false);
        h.online = true;

        // Privacy mode without browser storage keeps a usable manual recovery screen.
        h.sessionStorage.setItem = () => {
            throw Error("storage disabled");
        };
        studio.session = h.session;
        studio.expireSession(undefined, true);
        expect(h.reloads).toBe(1);
        expect(studio.reopeningSession).toBe(false);
        expect(studio.sessionIssue).toBeTruthy();
        expect(
            h.calls.some(
                (call) =>
                    call.options.method === "POST" && call.path !== "/v1/write",
            ),
        ).toBe(false);
    });

    it("authentication denials do not retry and local token mode remains available", async () => {
        const h = createHarness();
        const { studio } = h;
        for (const status of [401, 403]) {
            studio.session = h.session;
            studio.workspace = { tenant: "private" } as Workspace;
            h.route = async () => response(status, {}, true);
            const before = h.calls.length;
            await studio.connectCompanySession();
            expect(h.calls).toHaveLength(before + 1);
            expect(studio.session).toBeNull();
            expect(studio.workspace).toBeNull();
            expect(h.readTimers()).toHaveLength(0);
            expect(studio.sessionIssue).toBeTruthy();
        }
        studio.disconnect(false);
        h.route = async () => response(401, {});
        await studio.connectCompanySession();
        expect(studio.sessionIssue).toBe("");
        expect(studio.connectionIssue).toBe("");
        expect(studio.checkingSession).toBe(false);
        expect(studio.token).toBe("");
        expect(h.readTimers()).toHaveLength(0);

        studio.session = h.session;
        studio.workspace = { tenant: "private" } as Workspace;
        h.route = async () =>
            response(403, { detail: "Operation not permitted" });
        await failure(studio.api("/v1/example"));
        // A business rule is not logout.
        expect(studio.session?.email).toBe(h.session.email);
        h.route = async () => response(403, {}, true);
        await failure(studio.api("/v1/example"));
        expect(studio.session).toBeNull();
        expect(studio.workspace).toBeNull();
        expect(studio.sessionIssue).toMatch(/Company access was not accepted/);
        expect(h.readTimers()).toHaveLength(0);
    });

    it("identity change during recovery clears the old workspace", async () => {
        const h = createHarness();
        const { studio } = h;
        let probes = 0;
        h.route = async (path) =>
            path === "/v1/session"
                ? response(
                      200,
                      ++probes === 1
                          ? h.session
                          : {
                                ...h.session,
                                tenant: "different",
                                email: "different@example.com",
                            },
                  )
                : response(503, {});
        await studio.connectCompanySession();
        expect(studio.session?.email).toBe(h.session.email);
        const workspaceReads = () =>
            h.calls.filter((call) => call.path === "/v1/data/workspace").length;
        const before = workspaceReads();
        await h.tick();
        expect(studio.session).toBeNull();
        expect(studio.workspace).toBeNull();
        expect(studio.sessionIssue).toMatch(/account or workspace changed/);
        expect(workspaceReads()).toBe(before);
        expect(h.readTimers()).toHaveLength(0);
    });

    it("api never retries writes or exposes malformed response content", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "synthetic-token";
        for (const method of ["GET", "POST", "DELETE"]) {
            for (const mode of ["network", "gateway", "body"]) {
                h.route = async () => {
                    if (mode === "network") throw Error("PRIVATE-NETWORK");
                    return mode === "gateway"
                        ? response(502, {})
                        : response(200, "malformed");
                };
                const before = h.calls.length;
                const error = await failure(
                    studio.api("/v1/example", {
                        method,
                        body: method === "GET" ? undefined : "{}",
                    }),
                );
                expect(error.retryableRead).toBe(method === "GET");
                expect(error.message).not.toContain("PRIVATE");
                if (method !== "GET" && mode !== "gateway")
                    expect(error.message).toMatch(/outcome is unknown/);
                expect(h.calls).toHaveLength(before + 1);
                expect(h.readTimers()).toHaveLength(0);
            }
        }
        h.route = async () => response(409, { detail: "Conflict" });
        const conflict = await failure(studio.api("/v1/example"));
        expect(conflict.status).toBe(409);
        expect(conflict.retryableRead).toBe(false);
        h.route = async () => response(200, {});
        const blob: ApiError = await failure(
            studio.api("/v1/export", { blob: true }),
        );
        expect(blob.retryableRead).toBe(true);
        expect(blob.message).not.toContain("PRIVATE");
    });

    it("late workspace response preserves a newer inbox read", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "synthetic-token";
        let traceReads = 0;
        const snapshot = (id: string) => ({
            items: [
                {
                    id,
                    project: "synthetic",
                    status: "metadata_only",
                    body: { workflow: "test" },
                },
            ],
            errors: [],
            next_cursor: null,
        });
        const old = deferred<Response>();
        h.route = (path) =>
            path === "/v1/traces" && ++traceReads === 1
                ? old.wait()
                : path === "/v1/traces"
                  ? response(200, snapshot("current"))
                  : h.normal(path);
        const refreshing = studio.refresh();
        await until(() => old.requested);
        await refreshTraceData(studio);
        expect(studio.traces.items[0].id).toBe("current");
        old.resolve(response(200, snapshot("obsolete")));
        await refreshing;
        expect(studio.traces.items[0].id).toBe("current");
        expect(studio.workspace?.tenant).toBe("synthetic");
    });

    it("slow workspace refresh cannot restore a pre-request allowance", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.session = h.session;
        const workspace = deferred<Response>();
        h.route = async (path) =>
            path === "/v1/data/workspace"
                ? workspace.wait()
                : path === "/v1/inference/endpoints"
                  ? response(200, [{ requests_remaining: 5 }])
                  : h.normal(path);
        const stale = studio.refresh();
        await new Promise((resolve) => setImmediate(resolve));
        h.route = async (path) =>
            path === "/v1/inference/endpoints"
                ? response(200, [{ requests_remaining: 4 }])
                : h.normal(path);
        await refreshInference(studio);
        workspace.resolve(h.normal("/v1/data/workspace"));
        await stale;
        expect(studio.endpoints[0].requests_remaining).toBe(4);
        expect(studio.inference.usagePending).toBe(false);
        expect(studio.inference.usageError).toBe("");
        expect(h.calls.every(({ options }) => reads(options))).toBe(true);
    });
});
