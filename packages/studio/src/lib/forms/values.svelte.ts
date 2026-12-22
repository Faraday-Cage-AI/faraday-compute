import { json } from "#lib/format/index.ts";
import type { FieldPatch, FieldSpec } from "./fields.ts";

/**
 * What a control holds: a string for text, url, date, textarea, json and select fields,
 * `number | null` for number inputs (as Svelte's `bind:value` gives it), a boolean for a
 * checkbox and the checked option values, in option order, for "choices".
 */
export type FormValue = string | number | boolean | null | readonly string[];

/** The live values of a form, by field name. */
export type FormValues = Record<string, FormValue>;

const isSelect = (field: FieldSpec) =>
    field.options !== undefined &&
    field.type !== "choices" &&
    field.type !== "checkbox";

/** The value a control starts with, from the field's `value`. */
export function initialValue(field: FieldSpec): FormValue {
    const value = field.value;
    if (field.type === "checkbox") return Boolean(value);
    if (field.type === "choices")
        return Array.isArray(value) ? value.map(String) : [];
    if (isSelect(field)) {
        // A browser select with no matching value shows its first option.
        if (value !== null && value !== undefined) return String(value);
        const first = field.options?.[0];
        if (first === undefined) return "";
        return typeof first === "string" ? first : String(first.value);
    }
    if (field.type === "number") {
        if (value === null || value === undefined || value === "") return null;
        const number = Number(value);
        return Number.isNaN(number) ? null : number;
    }
    if (value === null || value === undefined) return "";
    if (field.type === "json" && typeof value === "object") return json(value);
    return String(value);
}

/**
 * The values of a form's controls. Keep one instance in feature state to remember a
 * draft between openings; forms otherwise create a fresh one each time they open.
 */
export class FormState {
    /** Return from onSubmit when a form section handles recovery inline. */
    static readonly keepOpen = Symbol("keep form open");

    values: FormValues = $state({});

    constructor(initial: FormValues = {}) {
        this.values = { ...initial };
    }

    /** Adds the initial value of every field without an entry. Existing entries are kept. */
    seed(fields: readonly FieldSpec[]): void {
        for (const field of fields) {
            if (field.type === "note" || Object.hasOwn(this.values, field.name))
                continue;
            this.values[field.name] = initialValue(field);
        }
    }
}

/**
 * Computes changes to fields from the live values, by field name. Runs inside
 * `$derived`, so it must not write state.
 */
export type FieldUpdate = (
    values: FormValues,
) => Readonly<Record<string, FieldPatch>>;

/** The fields with `update`'s patches merged in, in the same order. */
export function resolveFields(
    fields: readonly FieldSpec[],
    values: FormValues,
    update?: FieldUpdate,
): readonly FieldSpec[] {
    if (!update) return fields;
    const patches = update(values);
    return fields.map((field) =>
        Object.hasOwn(patches, field.name)
            ? { ...field, ...patches[field.name] }
            : field,
    );
}
