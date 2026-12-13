import type { Studio } from "#lib/state/studio.svelte.ts";
import type { EnvironmentWorker } from "../types.ts";

/**
 * Reads the comparison worker's availability into `studio.environmentWorker`. A failed
 * read leaves no status rather than an error, so existing reports stay usable.
 */
export async function refreshEnvironmentWorker(studio: Studio): Promise<void> {
    const epoch = studio.epoch;
    const worker = await studio
        .api<EnvironmentWorker>("/v1/environments/worker")
        .catch(() => null);
    if (studio.epoch !== epoch || !studio.connected) return;
    studio.environmentWorker = worker;
}
