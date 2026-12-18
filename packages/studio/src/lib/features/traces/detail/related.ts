import type { Studio } from "#lib/state/studio.svelte.ts";
import { errorMessage, readGuard } from "./trace.ts";
import type { TraceLinkItem, TraceRelated } from "./types.ts";

export interface TraceLinkRow {
    item: TraceLinkItem;
    depth: number;
    /** Reached only through a cycle in the parent links. */
    detached: boolean;
}

/**
 * The steps of a linked request in display order: each root, then its children after it,
 * then steps whose parent is outside the view, then anything left by a cycle. Every step
 * appears once.
 */
export function traceLinkRows(
    data: Pick<TraceRelated, "items">,
): TraceLinkRow[] {
    const items = [...(data.items ?? [])].sort((a, b) =>
        a.span_id.localeCompare(b.span_id),
    );
    const spans = new Set(items.map((item) => item.span_id));
    const visited = new Set<string>();
    const rows: TraceLinkRow[] = [];
    const children = new Map<string | null | undefined, TraceLinkItem[]>();
    for (const item of items) {
        const siblings = children.get(item.parent_span_id) ?? [];
        siblings.push(item);
        children.set(item.parent_span_id, siblings);
    }
    function visit(item: TraceLinkItem, depth: number, detached: boolean) {
        if (visited.has(item.span_id)) return;
        visited.add(item.span_id);
        rows.push({ item, depth, detached });
        for (const child of children.get(item.span_id) ?? [])
            visit(child, depth + 1, detached);
    }
    for (const item of items) if (!item.parent_span_id) visit(item, 0, false);
    for (const item of items)
        if (item.parent_span_id && !spans.has(item.parent_span_id))
            visit(item, 0, false);
    // A bounded graph can contain producer errors. Render every remaining step once.
    for (const item of items)
        if (!visited.has(item.span_id)) visit(item, 0, true);
    return rows;
}

/** Why the related view may be incomplete or out of order. */
export function traceRelatedWarnings(data: TraceRelated): string[] {
    const missing = data.missing_parents?.length ?? 0;
    return [
        data.truncated
            ? `Showing at most ${data.limit} of ${data.total} indexed steps. This is a partial view.`
            : "",
        missing
            ? `${missing} parent ${missing === 1 ? "step is" : "steps are"} outside this view. They may be unrecorded, undelivered, in another project, or beyond this view's limit.`
            : "",
        data.cycle_spans?.length
            ? "Some parent links form a cycle. Check the producing service before relying on their order."
            : "",
        data.errors?.length
            ? `${data.errors.length} records failed integrity checks and are excluded.`
            : "",
    ].filter(Boolean);
}

/** How a step relates to its parent. */
export function traceRelation(
    row: TraceLinkRow,
    cycles: ReadonlySet<string>,
    steps: ReadonlyMap<string, string>,
): string {
    if (cycles.has(row.item.span_id)) return "Cycle in parent links";
    if (row.detached) return "Connected to a cycle";
    return row.item.parent_span_id
        ? steps.has(row.item.parent_span_id)
            ? `Child of ${steps.get(row.item.parent_span_id)}`
            : "Parent outside this view"
        : "Root step";
}

export type TraceRelatedRead = { data: TraceRelated } | { error: string };

/**
 * Reads the work related to a trace for the detail with `key`. Resolves to null when the
 * connection changed, another view or form opened, the detail closed or `alive` turned
 * false meanwhile, so a late response never replaces the current view.
 */
export async function readTraceRelated(
    studio: Studio,
    id: string,
    key: string,
    alive: () => boolean = () => true,
): Promise<TraceRelatedRead | null> {
    const current = readGuard(studio, key, alive);
    try {
        const data = await studio.api<TraceRelated>(
            `/v1/traces/${encodeURIComponent(id)}/related`,
        );
        return current() ? { data } : null;
    } catch (reason) {
        return current() ? { error: errorMessage(reason) } : null;
    }
}
