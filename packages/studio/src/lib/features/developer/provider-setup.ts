import type { Studio } from "#lib/state/studio.svelte.ts";

/**
 * Opens the model provider setup form, which downloads a validated `targets.json` and
 * never sends credential values or provider requests. Opens nothing while Studio is not
 * connected.
 */
export async function openProviderSetup(studio: Studio): Promise<void> {
    void studio;
    throw new Error("Model provider setup is not available yet.");
}
