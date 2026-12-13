import { describe, expect, it } from "vitest";
import { nestFields, parseFields, type FieldSpec } from "#lib/forms/index.ts";

function form(entries: [string, string][]): FormData {
    const data = new FormData();
    for (const [k, v] of entries) data.append(k, v);
    return data;
}

describe("parseFields", () => {
    it("keeps text values as strings", () => {
        const fields: FieldSpec[] = [
            { name: "name", label: "Name", required: true },
            { name: "site", label: "Site", type: "url" },
        ];
        expect(
            parseFields(
                form([
                    ["name", "a"],
                    ["site", "https://x"],
                ]),
                fields,
            ),
        ).toEqual({ name: "a", site: "https://x" });
    });

    it("gives every checked value for choices, even none", () => {
        const fields: FieldSpec[] = [
            {
                name: "models",
                label: "Models",
                type: "choices",
                required: true,
            },
        ];
        expect(
            parseFields(
                form([
                    ["models", "a"],
                    ["models", "b"],
                ]),
                fields,
            ),
        ).toEqual({ models: ["a", "b"] });
        expect(parseFields(form([]), fields)).toEqual({ models: [] });
    });

    it("turns checkboxes into booleans", () => {
        const fields: FieldSpec[] = [
            { name: "on", label: "On", type: "checkbox" },
            { name: "off", label: "Off", type: "checkbox", required: true },
        ];
        expect(parseFields(form([["on", "on"]]), fields)).toEqual({
            on: true,
            off: false,
        });
    });

    it("turns numbers into numbers", () => {
        const fields: FieldSpec[] = [
            { name: "n", label: "N", type: "number" },
            { name: "r", label: "R", type: "number", required: true },
        ];
        expect(
            parseFields(
                form([
                    ["n", "2.5"],
                    ["r", ""],
                ]),
                fields,
            ),
        ).toEqual({ n: 2.5, r: 0 });
    });

    it("parses JSON", () => {
        const fields: FieldSpec[] = [
            { name: "scope", label: "Scope", type: "json", required: true },
        ];
        expect(
            parseFields(form([["scope", '{"site":"plant-a"}']]), fields),
        ).toEqual({ scope: { site: "plant-a" } });
        expect(parseFields(form([]), fields)).toEqual({ scope: null });
    });

    it("names the field when JSON is invalid", () => {
        const fields: FieldSpec[] = [
            { name: "scope", label: "Scope", type: "json", required: true },
        ];
        expect(() => parseFields(form([["scope", "{"]]), fields)).toThrow(
            "Scope must contain valid JSON.",
        );
        expect(() => parseFields(form([["scope", ""]]), fields)).toThrow(
            "Scope must contain valid JSON.",
        );
    });

    it("skips empty optional values but keeps empty required ones", () => {
        const fields: FieldSpec[] = [
            { name: "note", label: "Note", type: "textarea" },
            { name: "missing", label: "Missing" },
            { name: "extra", label: "Extra", type: "json" },
            { name: "count", label: "Count", type: "number" },
            { name: "name", label: "Name", required: true },
        ];
        expect(
            parseFields(
                form([
                    ["note", ""],
                    ["extra", ""],
                    ["count", ""],
                    ["name", ""],
                ]),
                fields,
            ),
        ).toEqual({ name: "" });
    });

    it("skips disabled fields of every type", () => {
        const fields: FieldSpec[] = [
            { name: "a", label: "A", required: true },
            { name: "b", label: "B", type: "choices" },
            { name: "c", label: "C", type: "checkbox" },
            { name: "d", label: "D", type: "json", required: true },
        ];
        const data = form([
            ["a", "x"],
            ["b", "y"],
            ["c", "on"],
            ["d", "{"],
        ]);
        expect(parseFields(data, fields, () => true)).toEqual({});
        expect(parseFields(data, fields, (name) => name !== "a")).toEqual({
            a: "x",
        });
    });

    it("skips notes and hidden or disabled fields", () => {
        const fields: FieldSpec[] = [
            { name: "intro", label: "Read this.", type: "note" },
            { name: "a", label: "A", required: true, hidden: true },
            { name: "b", label: "B", type: "checkbox", disabled: true },
            { name: "c", label: "C", type: "choices", hidden: true },
            { name: "d", label: "D", type: "json", disabled: true },
            { name: "e", label: "E", hidden: false, disabled: false },
        ];
        const data = form([
            ["intro", "x"],
            ["a", "x"],
            ["b", "on"],
            ["c", "y"],
            ["d", "{"],
            ["e", "kept"],
        ]);
        expect(parseFields(data, fields)).toEqual({ e: "kept" });
    });
});

describe("nestFields", () => {
    it("nests dotted keys and keeps plain ones", () => {
        expect(
            nestFields({
                name: "run",
                "compute_budget.max_gpu_hours": 4,
                "compute_budget.max_cost": 10,
                "resources.gpu": "a100",
                "a.b.c": true,
            }),
        ).toEqual({
            name: "run",
            compute_budget: { max_gpu_hours: 4, max_cost: 10 },
            resources: { gpu: "a100" },
            a: { b: { c: true } },
        });
    });

    it("lets later keys win on conflicts", () => {
        expect(nestFields({ a: 1, "a.b": 2 })).toEqual({ a: { b: 2 } });
        expect(nestFields({ "a.b": 2, a: 1 })).toEqual({ a: 1 });
    });

    it("keeps special keys as data", () => {
        const result = nestFields({ "__proto__.x": 1 });
        expect(Object.getPrototypeOf(result)).toBe(Object.prototype);
        expect(Object.hasOwn(result, "__proto__")).toBe(true);
        expect(({} as Record<string, unknown>).x).toBeUndefined();
    });

    it("returns an empty object for no values", () => {
        expect(nestFields({})).toEqual({});
    });
});
