import { workspaceFetch } from "./snapshot.ts";
import { rememberWorkspace } from "#lib/storage.ts";
import { locationLabel } from "#lib/format/index.ts";
import {
    ApiError,
    retryAfterMs,
    transportError,
    type ValidationIssue,
} from "./errors.ts";
import { workspacePath, type FetchFunction } from "./fetch.ts";

export interface ApiOptions {
    method?: string;
    body?: BodyInit | null;
    headers?: Record<string, string>;
    /** Return the Response instead of reading its body. */
    raw?: boolean;
    /** Read the body as a Blob instead of JSON. */
    blob?: boolean;
    /** Defaults to 30000. */
    timeoutMs?: number;
    signal?: AbortSignal;
}

/** The connection state a request reads and the session handling it can trigger. */
export interface ApiClient {
    readonly token: string;
    readonly workspaceId?: string;
    readonly session: object | null;
    readonly epoch: number;
    /** Requests that may change state and have not settled yet. */
    writes: number;
    readonly env: { readonly fetch: FetchFunction };
    expireSession(message?: string, recover?: boolean): void;
}

const connectionChanged =
    "The connection changed. Reconnect to load this record.";

function issueLine(issue: unknown): string {
    const { loc, msg } = (
        typeof issue === "object" && issue !== null ? issue : {}
    ) as { loc?: unknown; msg?: unknown };
    return `${locationLabel(loc)}: ${msg}`;
}

/** Sends one request without counting it as an in-flight write. */
export async function apiRequest<T = unknown>(
    client: ApiClient,
    path: string,
    options: ApiOptions = {},
): Promise<T> {
    if (!client.token && !client.session)
        throw new ApiError("Connect to this instance first.");
    const epoch = client.epoch;
    const {
        timeoutMs = 30000,
        raw = false,
        blob = false,
        signal,
        method,
        body,
        headers,
    } = options;
    const read = !method || method === "GET";
    const timeout = AbortSignal.timeout(timeoutMs);
    let response: Response;
    try {
        response = await workspaceFetch(
            client,
            workspacePath(client.workspaceId ?? "home", path),
            {
                ...(method === undefined ? {} : { method }),
                ...(body === undefined ? {} : { body }),
                headers: {
                    ...(client.token
                        ? { Authorization: `Bearer ${client.token}` }
                        : {}),
                    "Content-Type": "application/json",
                    "X-Requested-With": "XMLHttpRequest",
                    ...(client.session ? { "X-Faraday-CSRF": "1" } : {}),
                    ...headers,
                },
                cache: "no-store",
                credentials: "same-origin",
                redirect: "error",
                signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
            },
        );
    } catch {
        throw transportError(read);
    }
    if (epoch !== client.epoch) throw new ApiError(connectionChanged);
    if (!response.ok) {
        if (
            client.session &&
            (response.status === 401 ||
                (response.status === 403 &&
                    response.headers.get("X-Faraday-Authentication") ===
                        "company"))
        ) {
            const denied = response.status === 403;
            if (denied) rememberWorkspace("home");
            client.expireSession(
                denied
                    ? "Company access was not accepted. Check access, then sign in again."
                    : undefined,
                !denied,
            );
            throw new ApiError(
                denied
                    ? "Company access was not accepted. No request was retried."
                    : "Your company session ended. Sign in again. No request was retried.",
            );
        }
        let payload: unknown = {};
        try {
            payload = await response.json();
        } catch {
            // An unreadable error body falls back to the status message below.
        }
        const record = (
            typeof payload === "object" && payload !== null ? payload : {}
        ) as {
            detail?: unknown;
            request_id?: string;
            comparison_admission?: unknown;
        };
        const notAccepted =
            response.headers.get("X-Faraday-Request-Accepted") === "false";
        const wait = retryAfterMs(response);
        const detail =
            record.detail ??
            (response.status === 503 && notAccepted
                ? "Studio is restarting. This request was not submitted." +
                  (wait
                      ? " Try again in " +
                        wait / 1000 +
                        (wait === 1000 ? " second." : " seconds.")
                      : " Try again shortly.")
                : undefined);
        throw new ApiError(
            response.status === 401
                ? "Token not accepted. Check the token for this instance."
                : typeof detail === "string"
                  ? detail
                  : Array.isArray(detail)
                    ? detail.map(issueLine).join("\n")
                    : `Request failed (${response.status}).`,
            {
                status: response.status,
                fields: Array.isArray(detail)
                    ? (detail as ValidationIssue[])
                    : [],
                requestId: record.request_id,
                comparisonAdmission: record.comparison_admission,
                retryableRead:
                    read &&
                    ((response.status >= 500 && response.status <= 599) ||
                        (response.status === 429 && typeof wait === "number")),
                retryAfterMs: wait,
                notAccepted,
            },
        );
    }
    if (raw) return response as T;
    let result: unknown;
    try {
        result = await (blob ? response.blob() : response.json());
    } catch {
        // A proxy response or a truncated body is not evidence that a write failed.
        // Do not expose a parser error that may contain response content.
        throw transportError(read);
    }
    if (epoch !== client.epoch) throw new ApiError(connectionChanged);
    return result as T;
}

/** Sends a request, counting anything but GET and HEAD as a write until it settles. */
export async function api<T = unknown>(
    client: ApiClient,
    path: string,
    options: ApiOptions = {},
): Promise<T> {
    const method = options.method ?? "";
    const write =
        method !== "" && !["GET", "HEAD"].includes(method.toUpperCase());
    if (write) client.writes++;
    try {
        return await apiRequest<T>(client, path, options);
    } finally {
        if (write) client.writes--;
    }
}
