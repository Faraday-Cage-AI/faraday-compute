import {
    defaultFetch,
    studioReadTimeout,
    type FetchFunction,
} from "./fetch.ts";

/**
 * A failed member request. `status` is the HTTP status, or undefined when no readable
 * response arrived, so the outcome of a write is unknown.
 */
export class MemberRequestError extends Error {
    readonly status?: number;

    constructor(status?: number) {
        super(
            status === undefined
                ? "Request unavailable"
                : `Request failed (${status})`,
        );
        this.name = "MemberRequestError";
        this.status = status;
    }
}

export const memberReadTimeout = studioReadTimeout;
export const memberWriteTimeout = 150000;

/**
 * Requests for the company member chat. It holds no Studio state and sends only the
 * browser's same-origin cookie session; nothing is retried.
 */
export interface MemberClient {
    read<T = unknown>(path: string): Promise<T>;
    post<T = unknown>(
        path: string,
        body: unknown,
        headers: Record<string, string>,
    ): Promise<T>;
}

export function memberClient(send: FetchFunction = defaultFetch): MemberClient {
    async function request<T>(
        path: string,
        init: RequestInit,
        timeoutMs: number,
    ): Promise<T> {
        let response: Response;
        try {
            response = await send(path, {
                ...init,
                credentials: "same-origin",
                redirect: "error",
                cache: "no-store",
                signal: AbortSignal.timeout(timeoutMs),
            });
        } catch {
            throw new MemberRequestError();
        }
        if (!response.ok) throw new MemberRequestError(response.status);
        try {
            return (await response.json()) as T;
        } catch {
            // A truncated body says nothing about the outcome. Never expose its content.
            throw new MemberRequestError();
        }
    }

    return {
        read: (path) => request(path, {}, memberReadTimeout),
        post: (path, body, headers) =>
            request(
                path,
                { method: "POST", headers, body: JSON.stringify(body) },
                memberWriteTimeout,
            ),
    };
}
