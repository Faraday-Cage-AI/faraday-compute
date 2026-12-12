import { describe, expect, it } from "vitest";
import { createHarness } from "#lib/test/studio-harness.ts";
import {
    openTraceImpact,
    sourceBlockedReason,
    sourcePermissionTitle,
    sourceUseBlocked,
    sourceUseDisabledReason,
    tracesNeedingAttention,
    type SourceEligibility,
} from "./source-permission.ts";

const status = (
    overrides: Partial<SourceEligibility> = {},
): SourceEligibility => ({
    state: "eligible",
    usable: true,
    reason: "All source traces are approved.",
    ...overrides,
});

describe("source permission", () => {
    it("blocks use only when a status says the copy is not usable", () => {
        expect(sourceUseBlocked(null)).toBe(false);
        expect(sourceUseBlocked(undefined)).toBe(false);
        expect(sourceUseBlocked(status())).toBe(false);
        expect(
            sourceUseBlocked(status({ state: "blocked", usable: false })),
        ).toBe(true);
        expect(
            sourceUseDisabledReason(
                status({ state: "unavailable", usable: false }),
            ),
        ).toBe("Review source permissions before using this copy");
        expect(sourceUseDisabledReason(status())).toBeUndefined();
        expect(sourceBlockedReason).toBe(
            "Review source permissions before using this copy",
        );
    });

    it("titles the note by state", () => {
        expect(sourcePermissionTitle(status({ usable: false }))).toBe(
            "Source permission needs attention",
        );
        expect(sourcePermissionTitle(status())).toBe(
            "Source permissions checked",
        );
        expect(sourcePermissionTitle(status({ state: "independent" }))).toBe(
            "Independent import",
        );
    });

    it("lists the traces that are not approved", () => {
        expect(
            tracesNeedingAttention(
                status({
                    traces: [
                        { id: "t1", state: "approved" },
                        { id: "t2", state: "withdrawn" },
                        { id: "t3", state: "pending" },
                    ],
                }),
            ).map((t) => t.id),
        ).toEqual(["t2", "t3"]);
        expect(tracesNeedingAttention(status())).toEqual([]);
    });

    it("opens the trace impact view by trace id", () => {
        const h = createHarness();
        openTraceImpact(h.studio, "trace-9");
        expect(h.studio.detail).toEqual({
            key: "trace-impact:trace-9",
            title: "Where this trace is used",
            label: "Source permissions",
            view: "trace-impact",
            params: { id: "trace-9" },
        });
    });
});
