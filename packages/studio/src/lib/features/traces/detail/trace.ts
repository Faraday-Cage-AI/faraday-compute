import type { Studio } from "#lib/state/studio.svelte.ts";
import type { TraceDetail } from "./types.ts";

/** The heading of a trace: its operation, or its workflow when none was recorded. */
export const traceTitle = (record: Pick<TraceDetail, "body">): string =>
    record.body.operation || record.body.workflow;

/** Whether the trace still holds content that can be reviewed, corrected or withdrawn. */
export const traceAvailable = (status: string): boolean =>
    !["revoked", "expired"].includes(status);

/**
 * Whether the trace can become a reviewed example: pending, not from a comparison,
 * completed, without removed secrets and with request content.
 */
export function canApproveTrace(record: TraceDetail): boolean {
    return Boolean(
        record.status === "pending" &&
        !record.comparison &&
        record.body.outcome === "completed" &&
        !record.redactions &&
        record.body.content?.input,
    );
}

export function readTrace(studio: Studio, id: string): Promise<TraceDetail> {
    return studio.api<TraceDetail>(`/v1/traces/${encodeURIComponent(id)}`);
}

/** Shows the trace again after a change: reloads the open view or reopens it. */
export type Reopen = () => Promise<void>;

export const errorMessage = (reason: unknown): string =>
    reason instanceof Error ? reason.message : String(reason);

/**
 * A check that a read started now may still write: the same connection, no other view
 * or form opened since, and the detail with `key` still open.
 */
export function readGuard(
    studio: Studio,
    key: string,
    alive: () => boolean = () => true,
): () => boolean {
    const epoch = studio.epoch;
    const generation = studio.viewGeneration;
    return () =>
        alive() &&
        studio.epoch === epoch &&
        studio.viewGeneration === generation &&
        studio.detail?.key === key;
}

// Loaded on use: open.ts re-exports the modules that call this, and their unit tests
// run without SvelteKit.
export async function showPage(
    studio: Studio,
    page: "traces" | "environments",
): Promise<void> {
    if (studio.page === page) return;
    const [{ goto }, { resolve }] = await Promise.all([
        import("$app/navigation"),
        import("$app/paths"),
    ]);
    await goto(
        resolve(page === "traces" ? "/(app)/traces" : "/(app)/environments"),
    );
}
