import { expect, it } from "vitest";
import {
    describe,
    draftRule,
    inferFields,
    reason,
    sameRule,
} from "./checks.ts";

it("keeps the stock check separate from JSON and label drafts", () => {
    const rule = draftRule(
        "order_release",
        [{ name: "units", kind: "count" }],
        "private,labels",
    );
    expect(rule).toEqual({ mode: "order_release", fields: {}, labels: [] });
    expect(describe(rule)).toBe("Order release · stock and QA");
    expect(reason({ issue: "wrong_order_decision", field: null })).toBe(
        "Incorrect ship or hold decision",
    );
    expect(sameRule(rule, draftRule("labels", [], "ship,hold"))).toBe(false);
});

it("reduces an example to public field names and types in the browser", () => {
    const fields = inferFields(
        '{"id":"SENSITIVE","units":4,"valid":true,"items":[],"tax":1.2,"meta":{"other":"private"}}',
    );
    const rule = draftRule("json", fields, "");
    expect(rule.fields).toEqual({
        id: "text",
        units: "integer",
        valid: "boolean",
        items: "array",
        tax: "number",
        meta: "object",
    });
    expect(JSON.stringify(rule)).not.toContain("SENSITIVE");
    expect(JSON.stringify(rule)).not.toContain("private");
    expect(sameRule(rule, draftRule("json", fields.reverse(), ""))).toBe(true);
    expect(sameRule(rule, draftRule("json", [], ""))).toBe(false);
});
it("blocks non-object, empty and secret-shaped examples before a preview", () => {
    for (const value of [
        "null",
        "[]",
        "{}",
        "a",
        '{"x":null}',
        '{"x":""}',
        '{"api_key":"private"}',
        '{"__proto__":"x"}',
    ]) {
        expect(() => inferFields(value)).toThrow();
    }
});
it("separates public choices from old fields", () => {
    const fields = inferFields('{"units":4}');
    expect(draftRule("labels", fields, "ship, hold")).toEqual({
        mode: "labels",
        fields: {},
        labels: ["ship", "hold"],
    });
    expect(draftRule("off", fields, "ship, hold")).toEqual({
        mode: "off",
        fields: {},
        labels: [],
    });
    expect(() => draftRule("labels", fields, "only")).toThrow();
    expect(() => draftRule("labels", fields, "A,A")).toThrow();
    expect(() => draftRule("json", [...fields, ...fields], "")).toThrow();
});

it("binds preview approval to the input format, field order and both decisions", () => {
    const numeric = {
        task: "compare",
        input_format: "json",
        left: "Budget",
        right: "Expense",
        yes: "approve",
        no: "defer",
    } as const;
    const rule = draftRule(
        "numeric",
        [{ name: "ignored", kind: "text" }],
        "a,b",
        numeric,
    );
    expect(rule).toEqual({ mode: "numeric", fields: {}, labels: [], numeric });
    expect(describe(rule)).toBe(
        "JSON input · Budget ≥ Expense → approve, otherwise defer",
    );
    expect(sameRule(rule, { ...rule, numeric: { ...numeric } })).toBe(true);
    for (const change of [
        { left: "Expense", right: "Budget" },
        { no: "stop" },
        { input_format: "worksheet" },
        { task: "difference" },
    ] as const)
        expect(
            sameRule(rule, { ...rule, numeric: { ...numeric, ...change } }),
        ).toBe(false);
    expect(sameRule(rule, { ...rule, numeric: null })).toBe(false);
    for (const change of [
        { left: "Expense" },
        { no: "Approve" },
        { left: "api key" },
        { task: "extract" },
    ] as const)
        expect(() =>
            draftRule("numeric", [], "", { ...numeric, ...change }),
        ).toThrow();
    expect(draftRule("labels", [], "a,b", numeric).numeric).toBeUndefined();
});
