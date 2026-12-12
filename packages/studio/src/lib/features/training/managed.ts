import type { Studio } from "#lib/state/studio.svelte.ts";
import type { ManagedCatalog, ManagedRun, ManagedState } from "./types.ts";

/**
 * Poll key of managed run updates. Started with scope `"detail"` while a run's detail
 * view is open, and `"page"` while the run list is shown.
 */
export const managedPoll = "training.managed";

export function newManagedState(): ManagedState {
    return {
        catalog: null,
        items: [],
        tab: "runs",
        filter: "all",
        model: "",
        checkedAt: null,
        pending: null,
        error: "",
    };
}

export async function readManagedState(
    studio: Studio,
): Promise<Pick<ManagedState, "catalog" | "items" | "checkedAt" | "error">> {
    const [catalog, runs] = await Promise.all([
        studio.api<ManagedCatalog | null>("/v1/managed-runs/catalog"),
        studio.api<{ items: ManagedRun[] } | null>("/v1/managed-runs"),
    ]);
    if (
        !catalog ||
        !Array.isArray(catalog.models) ||
        !Array.isArray(runs?.items)
    )
        throw new Error("Training runs could not be loaded.");
    return { catalog, items: runs.items, checkedAt: Date.now(), error: "" };
}

export function stopManagedPolling(studio: Studio): void {
    studio.polls.stop(managedPoll);
}
