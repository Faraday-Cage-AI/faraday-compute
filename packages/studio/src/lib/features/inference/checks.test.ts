import { expect, it } from "vitest";
import { draftRule, inferFields, sameRule } from "./checks.ts";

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
