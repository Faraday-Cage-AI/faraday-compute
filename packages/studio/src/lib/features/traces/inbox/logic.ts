import type { TraceRecord } from "../types.ts";

const text = (value: unknown) =>
    value === undefined || value === null ? "" : String(value);

/** A trace's name in lists: its operation, or its workflow when none was recorded. */
export function traceTitle(record: TraceRecord): string {
    return text(record.body.operation || record.body.workflow);
}

/** What the inbox search matches for a trace. */
export function traceSearchText(record: TraceRecord): string {
    const { body } = record;
    const context = body.context as { trace_id?: unknown } | null | undefined;
    const comparison = record.comparison as { split?: unknown } | undefined;
    return `${text(body.workflow)} ${text(body.operation)} ${record.project} ${text(body.source_kind)} ${text(body.source_ref)} ${text(context?.trace_id)} ${record.status} ${comparison ? `comparison evaluation ${text(comparison.split)}` : ""}`;
}

/** Only review ordinary pending captures. Test comparisons must stay separate. */
export function needsReview(record: TraceRecord) {
    return record.status === "pending" && !record.comparison;
}

/** Counts for the inbox summary. Comparison captures are not reviewable examples. */
export function traceCounts(items: readonly TraceRecord[]) {
    return {
        review: items.filter(needsReview).length,
        approved: items.filter(
            (record) => record.status === "approved" && !record.comparison,
        ).length,
        metadata: items.filter((record) => record.status === "metadata_only")
            .length,
    };
}

export const retentionAttention = ["attention", "stopped", "unavailable"];

export const retentionLabels: Record<string, string> = {
    waiting: "Up to date",
    starting: "Starting",
    checking: "Checking",
    catching_up: "Catching up",
    attention: "Needs attention",
    stopped: "Not running",
    unavailable: "Status unavailable",
};
