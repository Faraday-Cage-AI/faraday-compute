import type {
    SourceEligibility,
    SourceTrace,
} from "#lib/features/plans/types.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";

export type { SourceEligibility, SourceTrace };

/** Why a control that uses a blocked source copy is disabled. */
export const sourceBlockedReason =
    "Review source permissions before using this copy";

/** Whether the source permission status blocks new use of the copy. */
export function sourceUseBlocked(
    status: SourceEligibility | null | undefined,
): boolean {
    return Boolean(status && !status.usable);
}

/** The reason to show on a control the status disables, or undefined when use is allowed. */
export function sourceUseDisabledReason(
    status: SourceEligibility | null | undefined,
): string | undefined {
    return sourceUseBlocked(status) ? sourceBlockedReason : undefined;
}

/** The heading of the source permission note. */
export function sourcePermissionTitle(status: SourceEligibility): string {
    if (!status.usable) return "Source permission needs attention";
    return status.state === "eligible"
        ? "Source permissions checked"
        : "Independent import";
}

/** Source traces that are not approved, which the person should review. */
export function tracesNeedingAttention(
    status: SourceEligibility,
): SourceTrace[] {
    return (status.traces ?? []).filter((trace) => trace.state !== "approved");
}

/** Opens the view that shows where a source trace is used. */
export function openTraceImpact(studio: Studio, traceId: string): void {
    studio.openDetail({
        key: `trace-impact:${traceId}`,
        title: "Where this trace is used",
        label: "Source permissions",
        view: "trace-impact",
        params: { id: traceId },
    });
}
