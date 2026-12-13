import type { Studio } from "#lib/state/studio.svelte.ts";
import {
    beginTraceRead,
    currentTraceRead,
    stopTraceWatch,
    validateTracePage,
} from "../live.ts";

const idOf = (value: unknown) => (value as { id?: unknown } | null)?.id;

/**
 * Appends the next older page of traces. Browsing history pauses live updates, so the
 * loaded rows stay until the person returns to the latest traces.
 */
export async function loadMoreTraces(studio: Studio): Promise<void> {
    const cursor = studio.traces.next_cursor;
    if (!cursor) return;
    studio.traceLive.history = true;
    stopTraceWatch(studio);
    const read = beginTraceRead(studio);
    const next = await studio.api(`/v1/traces?after=${cursor}`);
    if (!currentTraceRead(studio, read) || studio.page !== "traces") return;
    validateTracePage(next);
    const items = new Map(
        [...studio.traces.items, ...next.items].map((record) => [
            record.id,
            record,
        ]),
    );
    const errors = new Map(
        [...(studio.traces.errors ?? []), ...(next.errors ?? [])].map(
            (error) => [idOf(error), error],
        ),
    );
    studio.traces = {
        items: [...items.values()],
        errors: [...errors.values()],
        next_cursor: next.next_cursor,
    };
}
