import { describe, expect, it } from "vitest";
import {
    FormState,
    initialValue,
    resolveFields,
    type FieldSpec,
} from "#lib/forms/index.ts";

describe("initialValue", () => {
    it("gives checkboxes a boolean", () => {
        expect(initialValue({ name: "a", label: "A", type: "checkbox" })).toBe(
            false,
        );
        expect(
            initialValue({
                name: "a",
                label: "A",
                type: "checkbox",
                value: "yes",
            }),
        ).toBe(true);
    });

    it("gives choices the checked option values as strings", () => {
        const choices: FieldSpec = {
            name: "c",
            label: "C",
            type: "choices",
            options: ["a", "b"],
        };
        expect(initialValue(choices)).toEqual([]);
        expect(initialValue({ ...choices, value: [1, "b"] })).toEqual([
            "1",
            "b",
        ]);
    });

    it("gives a select its value or its first option", () => {
        const select: FieldSpec = {
            name: "s",
            label: "S",
            options: [
                { value: 1, label: "One" },
                { value: 2, label: "Two" },
            ],
        };
        expect(initialValue(select)).toBe("1");
        expect(initialValue({ ...select, value: 2 })).toBe("2");
        expect(initialValue({ ...select, value: null })).toBe("1");
        expect(initialValue({ ...select, options: ["x", "y"] })).toBe("x");
        expect(initialValue({ ...select, options: [] })).toBe("");
    });

    it("gives number inputs a number or null", () => {
        const number: FieldSpec = { name: "n", label: "N", type: "number" };
        expect(initialValue(number)).toBeNull();
        expect(initialValue({ ...number, value: null })).toBeNull();
        expect(initialValue({ ...number, value: "" })).toBeNull();
        expect(initialValue({ ...number, value: "x" })).toBeNull();
        expect(initialValue({ ...number, value: 0.5 })).toBe(0.5);
        expect(initialValue({ ...number, value: "3" })).toBe(3);
    });

    it("formats JSON objects and keeps JSON strings", () => {
        const field: FieldSpec = { name: "j", label: "J", type: "json" };
        expect(initialValue({ ...field, value: { a: 1 } })).toBe(
            '{\n  "a": 1\n}',
        );
        expect(initialValue({ ...field, value: "{}" })).toBe("{}");
        expect(initialValue(field)).toBe("");
    });

    it("gives other fields a string", () => {
        expect(initialValue({ name: "t", label: "T" })).toBe("");
        expect(initialValue({ name: "t", label: "T", value: 4 })).toBe("4");
        expect(
            initialValue({
                name: "d",
                label: "D",
                type: "date",
                value: "2024-01-02",
            }),
        ).toBe("2024-01-02");
        expect(
            initialValue({
                name: "x",
                label: "X",
                type: "textarea",
                value: null,
            }),
        ).toBe("");
    });
});

describe("FormState", () => {
    it("starts from a copy of the initial values", () => {
        const initial = { name: "a" };
        const state = new FormState(initial);
        state.values.name = "b";
        expect(initial.name).toBe("a");
        expect(new FormState().values).toEqual({});
    });

    it("seeds missing entries, keeps existing ones and skips notes", () => {
        const state = new FormState({ name: "draft", gone: "kept" });
        state.seed([
            { name: "name", label: "Name", value: "default" },
            { name: "steps", label: "Steps", type: "number", value: 2 },
            { name: "intro", label: "Read this.", type: "note" },
            { name: "on", label: "On", type: "checkbox" },
        ]);
        expect(state.values).toEqual({
            name: "draft",
            gone: "kept",
            steps: 2,
            on: false,
        });

        state.values.steps = null;
        state.seed([
            { name: "steps", label: "Steps", type: "number", value: 9 },
        ]);
        expect(state.values.steps).toBeNull();
    });
});

describe("resolveFields", () => {
    const fields: FieldSpec[] = [
        { name: "a", label: "A" },
        { name: "b", label: "B", required: true },
        { name: "c", label: "C", options: ["x", "y"] },
    ];

    it("returns the fields unchanged without an update", () => {
        expect(resolveFields(fields, {})).toBe(fields);
    });

    it("merges each field's patch in order and keeps the others", () => {
        const resolved = resolveFields(fields, { a: "on" }, (values) => ({
            b: { required: values.a !== "on", hidden: true },
            c: { options: ["y"] },
        }));
        expect(resolved).toHaveLength(3);
        expect(resolved.map((f) => f.name)).toEqual(["a", "b", "c"]);
        expect(resolved[0]).toBe(fields[0]);
        expect(resolved[1]).toEqual({
            name: "b",
            label: "B",
            required: false,
            hidden: true,
        });
        expect(resolved[2].options).toEqual(["y"]);
        expect(fields[1].required).toBe(true);
    });

    it("ignores patches for unknown names", () => {
        const resolved = resolveFields(fields, {}, () => ({
            missing: { hidden: true },
        }));
        expect(resolved).toEqual(fields);
        expect(resolved).toHaveLength(3);
    });
});
