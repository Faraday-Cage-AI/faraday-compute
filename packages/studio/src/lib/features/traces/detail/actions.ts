import type { Studio } from "#lib/state/studio.svelte.ts";

/** Opens "Record a trace". Returns false when the form did not open. */
export function openRecordTrace(studio: Studio): boolean {
    void studio;
    throw new Error("Recording traces is not available yet.");
}

/**
 * Opens "Build a workflow environment" from reviewed traces. `previous` restores the
 * name and trace selection. Returns false when the form did not open.
 */
export function planTraceEnvironment(
    studio: Studio,
    previous?: { name?: string; trace_ids?: string[] },
): boolean {
    void studio;
    void previous;
    throw new Error("Building environments from traces is not available yet.");
}
