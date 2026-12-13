import { vi } from "vitest";
import type { ApiError } from "#lib/api/errors.ts";
import type { Workspace } from "#lib/features/data/types.ts";
import type { Timers } from "#lib/polling/registry.ts";
import type { CompanySession } from "#lib/session/types.ts";
import { Studio } from "#lib/state/studio.svelte.ts";

export interface Call {
    path: string;
    options: RequestInit & { headers: Record<string, string> };
}

export type Route = (
    path: string,
    options: RequestInit,
) => Response | Promise<Response>;

interface FakeTimer {
    fn: () => unknown;
    delay: number;
}

/** A response like the old browser tests used: `company` answers every header lookup. */
export function response(
    status: number,
    body: unknown,
    company = false,
    headers: Record<string, string> = {},
): Response {
    return {
        status,
        ok: status >= 200 && status < 300,
        headers: {
            get: (name: string) =>
                name in headers ? headers[name] : company ? "company" : null,
        },
        json: async () => {
            if (body === "malformed") throw Error("PRIVATE-RESPONSE");
            return body;
        },
        blob: async () => {
            throw Error("PRIVATE-BLOB");
        },
    } as unknown as Response;
}

export function companySession(): CompanySession {
    return {
        method: "cloudflare_access",
        email: "operator@example.com",
        tenant: "synthetic",
        role: "operator",
        expires_at: Math.floor(Date.now() / 1000) + 3600,
    };
}

/**
 * A Studio wired to a fake fetch, recorded timers, a reload counter, an online flag and
 * in-memory session storage. Read timers are those of at most 30 seconds; the session
 * expiry timer is the long one.
 */
export function createHarness() {
    const session = companySession();
    const normal = (path: string) =>
        response(
            200,
            path === "/v1/session"
                ? session
                : path === "/openapi.json"
                  ? { components: { schemas: {} }, paths: {} }
                  : path === "/v1/training-records?limit=100"
                    ? { items: [], errors: [], next_cursor: null }
                    : path === "/v1/traces" || path === "/v1/inference/aliases"
                      ? { items: [], errors: [], next_cursor: null }
                      : path === "/v1/trace-credentials"
                        ? { items: [], errors: [] }
                        : path === "/v1/inference/trace-delivery"
                          ? {}
                          : path === "/v1/data/workspace"
                            ? { tenant: "synthetic", errors: [], artifacts: [] }
                            : [],
        );
    const calls: Call[] = [];
    const timers = new Map<number, FakeTimer>();
    let nextTimer = 0;
    const fakeTimers: Timers = {
        setTimeout: (fn, delay) => {
            const id = ++nextTimer;
            timers.set(id, { fn, delay });
            return id;
        },
        clearTimeout: (id) => void timers.delete(id as number),
    };
    const storage = new Map<string, string>();
    const sessionStorage = {
        getItem: (key: string): string | null => storage.get(key) ?? null,
        setItem: (key: string, value: string): void =>
            void storage.set(key, value),
    };
    vi.stubGlobal("sessionStorage", sessionStorage);

    const harness = {
        session,
        calls,
        timers,
        storage,
        sessionStorage,
        normal,
        response,
        route: (async (path) => normal(path)) as Route,
        reloads: 0,
        assigned: [] as string[],
        replaced: [] as string[],
        /** Files the Studio offered for download, in order. */
        downloads: [] as { blob: Blob; filename: string }[],
        online: true,
        controllerAborts: 0,
        studio: undefined as unknown as Studio,
        readTimers: () =>
            [...timers].filter(([, timer]) => timer.delay <= 30000),
        /** Scheduled session expiry timers. */
        sessionTimers: () =>
            [...timers.values()].filter((timer) => timer.delay > 30000),
        async tick(): Promise<number> {
            const [id, timer] = harness.readTimers()[0] ?? [];
            if (id === undefined || !timer)
                throw new Error("Missing read retry");
            timers.delete(id);
            await timer.fn();
            return timer.delay;
        },
        /** Makes `studio.inference.controller` count its aborts, as a pending stream would. */
        trackController() {
            harness.studio.inference.controller = {
                abort: () => {
                    harness.controllerAborts++;
                },
            } as unknown as AbortController;
        },
    };
    harness.studio = new Studio({
        fetch: async (path, options) => {
            calls.push({ path, options: options as Call["options"] });
            return harness.route(path, options);
        },
        reload: () => {
            harness.reloads++;
        },
        assign: (url) => {
            harness.assigned.push(url);
        },
        replace: (url) => {
            harness.replaced.push(url);
        },
        online: () => harness.online,
        save: (blob, filename) => {
            harness.downloads.push({ blob, filename });
        },
        timers: fakeTimers,
    });
    harness.trackController();
    return harness;
}

export type Harness = ReturnType<typeof createHarness>;

/**
 * Puts the harness Studio where a successful token connection leaves it: connected, done
 * checking the session and with `workspace` loaded. Other records stay empty until a test
 * sets them.
 */
export function connectHarness(
    harness: Harness,
    workspace: Partial<Workspace> = {},
): Harness {
    const { studio } = harness;
    studio.checkingSession = false;
    studio.token = "t".repeat(64);
    studio.workspace = {
        tenant: "synthetic",
        errors: [],
        artifacts: [],
        ...workspace,
    };
    return harness;
}

/** A response or value the test releases later. `requested` turns true once it is awaited. */
export function deferred<T>() {
    let resolve!: (value: T) => void;
    const promise = new Promise<T>((settle) => (resolve = settle));
    const gate = {
        requested: false,
        resolve: (value: T) => resolve(value),
        wait(): Promise<T> {
            gate.requested = true;
            return promise;
        },
    };
    return gate;
}

/** The ApiError a request rejected with. Fails the test if it resolved. */
export async function failure(request: Promise<unknown>): Promise<ApiError> {
    try {
        await request;
    } catch (error) {
        return error as ApiError;
    }
    throw new Error("Expected the request to fail");
}

/** Resolves once `ready()` holds, letting pending promise callbacks run in between. */
export async function until(ready: () => boolean): Promise<void> {
    for (let turn = 0; !ready(); turn++) {
        if (turn > 1000) throw new Error("Condition never held");
        await Promise.resolve();
    }
}
