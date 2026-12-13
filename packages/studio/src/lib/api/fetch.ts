export type FetchFunction = (
    input: string,
    init: RequestInit,
) => Promise<Response>;

/** The browser's fetch, looked up on every call so a replaced global applies. */
export const defaultFetch: FetchFunction = (input, init) => fetch(input, init);

/** Asks which company identity the browser's cookie session belongs to. */
export function requestSession(send: FetchFunction): Promise<Response> {
    return send("/v1/session", {
        headers: { "X-Requested-With": "XMLHttpRequest" },
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
        signal: AbortSignal.timeout(15000),
    });
}
