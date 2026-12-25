import { studioReadTimeout } from "./fetch.ts";
import type { ApiClient } from "./request.ts";

type Snapshot = Record<string, { status: number; body: unknown }>;

// Only calls made synchronously by one refresh share this read. No response
// cache survives the turn or crosses a write, workspace, or identity boundary.
const snapshots = new WeakMap<ApiClient, Promise<Snapshot | Response>>();

export function startSnapshot(client: ApiClient) {
    const pending = client.env
        .fetch("/cloud/snapshot", {
            credentials: "same-origin",
            cache: "no-store",
            redirect: "error",
            headers: { "X-Requested-With": "XMLHttpRequest" },
            signal: AbortSignal.timeout(studioReadTimeout),
        })
        .then(async (result) => {
            if (!result.ok) return result;
            return (await result.json()) as Snapshot;
        });
    snapshots.set(client, pending);
    queueMicrotask(() => {
        if (snapshots.get(client) === pending) snapshots.delete(client);
    });
}

export async function workspaceFetch(
    client: ApiClient,
    path: string,
    init: RequestInit,
) {
    const snapshot = snapshots.get(client);
    if (init.method && init.method !== "GET") snapshots.delete(client);
    else if (snapshot && !client.token && client.session) {
        const entries = await snapshot;
        init.signal?.throwIfAborted();
        if (entries instanceof Response) return entries.clone();
        if (Object.hasOwn(entries, path)) {
            const item = entries[path];
            return Response.json(item.body, { status: item.status });
        }
    }
    return client.env.fetch(path, init);
}
