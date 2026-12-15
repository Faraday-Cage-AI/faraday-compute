import { expect, it } from "vitest";
import {
    batchDetailParams,
    batchOrder,
    batchPrompts,
    batchReplies,
    batchSubmitLabel,
    batchSizes,
    pasteLimit,
    batchView,
} from "./batch.ts";
import { modelBatchSize, modelSessionAction } from "./session.ts";
import { trainedModel } from "./testing/fixtures.ts";

const session = "b".repeat(32);

it("only regroups a paste if it reduces estimated padding for the actual sizes", () => {
    expect(batchOrder(["a", "b", "c", "d", "e"], [3, 2])).toEqual([
        0, 1, 2, 3, 4,
    ]);
    expect(batchOrder(["long", "a", "long"], [3])).toEqual([0, 1, 2]);
    expect(batchOrder(["界", "bb", "界", "a", "a"], [3, 2])).toEqual([
        0, 1, 2, 3, 4,
    ]);
    expect(batchOrder(["界", "bb", "a", "界", "a"], [3, 2])).toEqual([
        2, 4, 1, 0, 3,
    ]);
    expect(batchOrder(["aaaa", "aaaa", "x", "x"], [2, 2])).toEqual([
        0, 1, 2, 3,
    ]);
});

function batchModel() {
    const m = trainedModel();
    Object.assign(m.serving, {
        available: true,
        state: "serving",
        session_id: session,
        model: `managed-${session}`,
        max_batch_size: 4,
        in_flight: 0,
        requests_remaining: 8,
        max_output_tokens: 96,
        request_hold_usd: "0.010000",
    });
    return m;
}

it("test_batch_form_limits_and_receipts_are_bound_to_one_session", () => {
    const m = batchModel();
    const model = `managed-${session}`;
    expect(modelSessionAction(m, null)).toEqual({ kind: "try", batch: 4 });
    expect(batchPrompts("  a  \r\n\nb\n")).toEqual(["  a  ", "b"]);

    const items = [{ id: "one" }, { id: "two" }];
    const result = {
        model,
        items: items.map(({ id }) => ({
            id,
            model,
            choices: [
                { message: { content: "<private>" }, finish_reason: "length" },
            ],
        })),
    };
    const view = batchReplies(result, model, items);
    expect(view.replies).toEqual([
        {
            id: "one",
            label: "Reply 1 · Output limit reached",
            text: "<private>",
        },
        {
            id: "two",
            label: "Reply 2 · Output limit reached",
            text: "<private>",
        },
    ]);
    expect(batchView(batchDetailParams(view))).toEqual(view);
    expect(() => batchReplies(result, model, [...items].reverse())).toThrow(
        /Unmatched/,
    );
    expect(() =>
        batchReplies({ ...result, model: "managed-other" }, model, items),
    ).toThrow(/Incomplete/);
    expect(() =>
        batchReplies({ ...result, items: result.items.slice(1) }, model, items),
    ).toThrow(/Incomplete/);
    const textless = structuredClone(result);
    textless.items[1].choices = [];
    expect(() => batchReplies(textless, model, items)).toThrow(/Unmatched/);

    expect(batchSubmitLabel(3, 4, "0.010000", false)).toBe(
        "Run 3 prompts · $0.03 hold",
    );
    expect(batchSubmitLabel(1, 4, "0.010000", false)).toBe("Run batch");
    expect(batchSubmitLabel(5, 4, "0.010000", false)).toBe("Run batch");
    expect(batchSubmitLabel(2, 4, "0.010000", true)).toBe("Run batch");
    const ids = { kind: "receipts" as const, ids: ["one", "two"] };
    expect(batchView(batchDetailParams(ids))).toEqual(ids);
    expect(batchView({ kind: "results", replies: "[{}]" })).toEqual({
        kind: "receipts",
        ids: [],
    });

    m.serving.max_batch_size = 20;
    expect(modelBatchSize(m)).toBe(8);
    m.serving.requests_remaining = 100;
    m.serving.max_batch_size = 24;
    expect(modelBatchSize(m)).toBe(24);
    expect(batchSizes(24, modelBatchSize(m))).toEqual([24]);
    m.serving.max_batch_size = 64;
    expect(modelBatchSize(m)).toBe(32);
    m.serving.budget_requests_remaining = 7;
    expect(modelBatchSize(m)).toBe(7);
    m.serving.budget_requests_remaining = 1;
    expect(modelBatchSize(m)).toBe(0);
    m.serving.budget_requests_remaining = 24;
    m.serving.in_flight = 1;
    expect(modelSessionAction(m, null)).toEqual({ kind: "try", batch: 0 });
    m.serving.in_flight = 0;
    m.serving.max_batch_size = 1;
    expect(modelBatchSize(m)).toBe(0);
    m.serving.max_batch_size = 4;
    m.serving.model = "managed-" + "c".repeat(32);
    expect(modelBatchSize(m)).toBe(0);
    m.serving.model = model;
    m.access.allowed = false;
    expect(modelSessionAction(m, null).kind).not.toBe("try");
    expect(modelBatchSize(m)).toBe(0);
});

it("packs a paste in the fewest calls and never leaves a singleton", () => {
    expect(batchSizes(10, 4)).toEqual([4, 4, 2]);
    expect(batchSizes(9, 4)).toEqual([4, 3, 2]);
    expect(batchSizes(3, 2)).toEqual([]);
    expect(batchSizes(129, 4)).toEqual([]);
    for (let width = 3; width <= 32; width++) {
        for (let count = 2; count <= 128; count++) {
            const sizes = batchSizes(count, width);
            expect(sizes).toHaveLength(Math.ceil(count / width));
            expect(sizes.every((n) => n >= 2 && n <= width)).toBe(true);
            expect(sizes.reduce((sum, v) => sum + v, 0)).toBe(count);
        }
    }
});

it("caps a paste by both allowances and shows the full hold before sending", () => {
    expect(pasteLimit(4, 36, 10)).toBe(10);
    expect(pasteLimit(4, 5, 16)).toBe(5);
    expect(pasteLimit(4, 999, 999)).toBe(128);
    expect(pasteLimit(4, 10, 0)).toBe(0);
    expect(pasteLimit(4, 10, undefined)).toBe(4);
    expect(pasteLimit(0, 32, 32)).toBe(0);
    expect(pasteLimit(2, 32, 32)).toBe(2);
    expect(batchSubmitLabel(10, 10, "0.01", false, 4)).toBe(
        "Run 10 prompts · 3 batches · $0.1 hold",
    );
    expect(batchSubmitLabel(11, 10, "0.01", false, 4)).toBe("Run batch");
    const partial = {
        kind: "receipts" as const,
        ids: ["second"],
        unsent: 2,
        replies: [{ id: "first", label: "Reply 1", text: "ok" }],
    };
    expect(batchView(batchDetailParams(partial))).toEqual(partial);
});
