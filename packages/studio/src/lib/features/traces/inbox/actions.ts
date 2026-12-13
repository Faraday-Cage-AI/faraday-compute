import type { Studio } from "#lib/state/studio.svelte.ts";
import { refreshTraceData } from "../data.ts";
import { openTrace } from "../open.ts";

interface RetentionCheck {
    removed: number;
    remaining: number;
}

/** Runs a retention cleanup now, then reads the inbox and cleanup status again. */
export async function checkTraceRetention(studio: Studio): Promise<void> {
    try {
        const result = await studio.post<RetentionCheck>(
            "/v1/traces/retention/check",
        );
        studio.notify(
            `${result.removed} expired records cleaned up. ${result.remaining ? `${result.remaining} still waiting.` : "No expired content waiting."}`,
        );
    } finally {
        await refreshTraceData(studio).catch(() =>
            studio.notify("Cleanup status could not refresh.", true),
        );
    }
}

/** Records the synthetic example trace, reloads the workspace and opens it for review. */
export async function tryTraceExample(studio: Studio): Promise<void> {
    const epoch = studio.epoch;
    const record = await studio.post<{ id: string }>("/v1/traces/example");
    await studio.refresh();
    if (epoch !== studio.epoch) return;
    openTrace(studio, { id: record.id });
}
