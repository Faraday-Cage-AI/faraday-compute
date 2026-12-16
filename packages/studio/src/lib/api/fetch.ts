export type FetchFunction = (
    input: string,
    init: RequestInit,
) => Promise<Response>;

/** The browser's fetch, looked up on every call so a replaced global applies. */
export const defaultFetch: FetchFunction = (input, init) => fetch(input, init);

export function workspacePath(id: string, path: string): string {
    if (
        id === "home" ||
        !path.startsWith("/v1/") ||
        /^\/v1\/workspaces(?:\/|$)/.test(path)
    )
        return path;
    if (!/^ws-[a-f0-9]{16}$/.test(id) || path.split("?")[0].includes(".."))
        throw new Error("Invalid workspace address.");
    return "/w/" + id + path;
}

/** Asks which company identity the browser's cookie session belongs to. */
export function requestSession(
    send: FetchFunction,
    space = "home",
    choose = false,
): Promise<Response> {
    return send(
        choose ? "/v1/session?choose=1" : workspacePath(space, "/v1/session"),
        {
            headers: { "X-Requested-With": "XMLHttpRequest" },
            credentials: "same-origin",
            cache: "no-store",
            redirect: "error",
            signal: AbortSignal.timeout(15000),
        },
    );
}
