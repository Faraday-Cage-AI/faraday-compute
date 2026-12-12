import { afterEach, describe, expect, it, vi } from "vitest";
import { createHarness } from "#lib/test/studio-harness.ts";
import {
    applyTraceRead,
    beginTraceRead,
    currentTraceRead,
    tracePageChanged,
    validateTracePage,
} from "./live.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const row = {
    id: "t1",
    project: "synthetic",
    status: "metadata_only",
    body: { workflow: "test" },
};
const page = { items: [row], errors: [], next_cursor: null };
const data = {
    traces: page,
    traceDelivery: {},
    traceCredentials: { items: [], errors: [] },
    traceRetention: null,
};

describe("trace reads", () => {
    it("accepts only well-formed inbox pages", () => {
        expect(() => validateTracePage(page)).not.toThrow();
        expect(() =>
            validateTracePage({ ...page, next_cursor: 5 }),
        ).not.toThrow();
        for (const invalid of [
            null,
            [],
            { ...page, errors: undefined },
            { ...page, next_cursor: 0 },
            { ...page, next_cursor: "2" },
            { ...page, items: Array.from({ length: 101 }, () => row) },
            { ...page, items: [{ ...row, body: [] }] },
            { ...page, items: [{ ...row, id: 1 }] },
        ]) {
            expect(() => validateTracePage(invalid)).toThrow(
                "Could not reach this instance. Check the connection and try again.",
            );
        }
    });

    it("applies only the latest read for the current connection", () => {
        const { studio } = createHarness();
        studio.token = "t";
        const first = beginTraceRead(studio);
        const second = beginTraceRead(studio);
        expect(currentTraceRead(studio, first)).toBe(false);
        expect(applyTraceRead(studio, first, data)).toBe(false);
        expect(studio.traces.items).toEqual([]);

        expect(applyTraceRead(studio, second, data)).toBe(true);
        expect(studio.traces.items[0].id).toBe("t1");
        expect(studio.traceLive).toMatchObject({
            phase: "current",
            needsCheck: false,
            history: false,
            delay: null,
        });
        expect(studio.traceLive.checkedAt).toBeTypeOf("number");

        const third = beginTraceRead(studio);
        tracePageChanged(studio);
        expect(currentTraceRead(studio, third)).toBe(false);
        const fourth = beginTraceRead(studio);
        studio.epoch++;
        expect(currentTraceRead(studio, fourth)).toBe(false);
    });

    it("rejects a read without credentials or delivery settings", () => {
        const { studio } = createHarness();
        studio.token = "t";
        expect(() =>
            applyTraceRead(studio, beginTraceRead(studio), {
                ...data,
                traceDelivery: [],
            }),
        ).toThrow("Could not reach this instance");
        expect(() =>
            applyTraceRead(studio, beginTraceRead(studio), {
                ...data,
                traceCredentials: {},
            }),
        ).toThrow("Could not reach this instance");
    });
});
