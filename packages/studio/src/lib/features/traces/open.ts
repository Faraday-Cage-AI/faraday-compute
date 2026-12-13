import type { Studio } from "#lib/state/studio.svelte.ts";

export { openTraceImpact } from "#lib/features/environments/source-permission.ts";

/** Opens a trace for review. Without its title the view retitles itself once it loads. */
export function openTrace(
    studio: Studio,
    trace: { id: string; title?: string },
): void {
    studio.openDetail({
        key: `trace:${trace.id}`,
        title: trace.title || "Trace",
        label: "Trace review",
        view: "trace",
        params: { id: trace.id },
    });
}

/** Opens the work related to a trace: its parents and children. */
export function openTraceRelated(studio: Studio, traceId: string): void {
    studio.openDetail({
        key: `trace-related:${traceId}`,
        title: "Related work",
        label: "Request details",
        view: "trace-related",
        params: { id: traceId },
    });
}

export { openRecordTrace, planTraceEnvironment } from "./detail/actions.ts";
