import type { Studio } from "#lib/state/studio.svelte.ts";

/** Copies `text` and announces `notice`. A refused clipboard rejects with its error. */
export async function copyText(
    studio: Studio,
    text: string,
    notice: string,
): Promise<void> {
    await navigator.clipboard.writeText(text);
    studio.notify(notice);
}
