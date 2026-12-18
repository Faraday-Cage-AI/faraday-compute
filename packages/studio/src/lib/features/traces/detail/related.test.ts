import { expect, it } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";
import { openTraceRelated } from "../open.ts";
import {
    readTraceRelated,
    traceLinkRows,
    traceRelatedWarnings,
    traceRelation,
} from "./related.ts";
import { step } from "./testing/fixtures.ts";
import type { TraceRelated } from "./types.ts";

const related = (): TraceRelated => ({
    anchor_id: "b",
    project: "synthetic",
    evidence_kind: "synthetic",
    context: { trace_id: "123" },
    total: 101,
    limit: 100,
    truncated: true,
    items: [
        step("b", "a"),
        step("orphan", "missing"),
        step("a", null),
        step("x", "y"),
        step("y", "x"),
    ],
    missing_parents: ["missing"],
    cycle_spans: ["x", "y"],
    errors: [{ id: "bad" }],
});

it("test_related_view_shows_children_after_parents_and_handles_missing_parents_and_cycles", () => {
    const data = related();
    const rows = traceLinkRows(data);

    expect(rows.map((row) => [row.item.id, row.depth, row.detached])).toEqual([
        ["a", 0, false],
        ["b", 1, false],
        ["orphan", 0, false],
        ["x", 0, true],
        ["y", 1, true],
    ]);
    const warnings = traceRelatedWarnings(data).join("\n");
    for (const text of [
        "partial view",
        "parent step is outside",
        "form a cycle",
        "failed integrity",
    ])
        expect(warnings).toContain(text);
    const cycles = new Set(data.cycle_spans);
    expect(
        rows.map((row) =>
            traceRelation(row, cycles, new Map([["a", "step 1"]])),
        ),
    ).toEqual([
        "Root step",
        "Child of step 1",
        "Parent outside this view",
        "Cycle in parent links",
        "Cycle in parent links",
    ]);
});

it("names a step reached only through a cycle", () => {
    const rows = traceLinkRows({
        items: [step("x", "y"), step("y", "x"), step("z", "y")],
    });
    expect(
        rows.map((row) => traceRelation(row, new Set(["x", "y"]), new Map())),
    ).toEqual([
        "Cycle in parent links",
        "Cycle in parent links",
        "Connected to a cycle",
    ]);
});

it("test_related_response_cannot_reopen_closed_or_replaced_detail_or_changed_session", async () => {
    const h = connectHarness(createHarness());
    let alive = true;
    const invalidations = [
        () => h.studio.closeDetail(),
        () =>
            h.studio.openDetail({
                key: "trace:other",
                title: "Trace",
                label: "Trace review",
                view: "trace",
                params: { id: "other" },
            }),
        () => h.studio.epoch++,
        () => h.studio.nextViewGeneration(),
        () => {
            alive = false;
        },
    ];
    for (const invalidate of invalidations) {
        alive = true;
        const gate = deferred<Response>();
        h.route = () => gate.wait();
        openTraceRelated(h.studio, "a");
        const key = h.studio.detail?.key ?? "";
        const pending = readTraceRelated(h.studio, "a", key, () => alive);
        invalidate();
        gate.resolve(h.response(200, { anchor_id: "a", context: null }));
        expect(await pending).toBeNull();
    }

    openTraceRelated(h.studio, "a");
    h.route = async () => h.response(200, { anchor_id: "a", context: null });
    expect(await readTraceRelated(h.studio, "a", "trace-related:a")).toEqual({
        data: { anchor_id: "a", context: null },
    });
    h.route = async () => h.response(404, { detail: "Not found" });
    expect(await readTraceRelated(h.studio, "a", "trace-related:a")).toEqual({
        error: "Not found",
    });
});
