import type { FieldSpec } from "./fields.ts";

export type FieldValues = Record<string, unknown>;

/**
 * Reads submitted values for the given fields. "choices" gives every checked value,
 * checkboxes give booleans, "number" gives a number and "json" is parsed. Empty
 * optional values, notes and hidden or disabled fields are left out. `isDisabled` also
 * leaves out fields whose controls are disabled. Throws when JSON is invalid.
 */
export function parseFields(
    data: FormData,
    fields: readonly FieldSpec[],
    isDisabled: (name: string) => boolean = () => false,
): FieldValues {
    const result: FieldValues = {};
    for (const f of fields) {
        if (f.type === "note" || f.hidden || f.disabled || isDisabled(f.name))
            continue;
        if (f.type === "choices") {
            result[f.name] = data.getAll(f.name);
            continue;
        }
        const value = data.get(f.name);
        if (f.type === "checkbox") {
            result[f.name] = Boolean(value);
            continue;
        }
        if ((value === null || value === "") && !f.required) continue;
        if (f.type === "json") {
            try {
                // A missing required value parses as null, as String(null) is "null".
                result[f.name] = JSON.parse(String(value));
            } catch {
                throw new Error(`${f.label} must contain valid JSON.`);
            }
        } else result[f.name] = f.type === "number" ? Number(value) : value;
    }
    return result;
}

function assign(target: FieldValues, key: string, value: unknown): void {
    // defineProperty keeps keys such as "__proto__" as plain data.
    Object.defineProperty(target, key, {
        value,
        enumerable: true,
        writable: true,
        configurable: true,
    });
}

function isRecord(value: unknown): value is FieldValues {
    return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Nests dotted keys, so { "resources.gpu": 1 } becomes { resources: { gpu: 1 } }.
 * Later keys win when a plain value and a nested one share a name.
 */
export function nestFields(values: FieldValues): FieldValues {
    const result: FieldValues = {};
    for (const [key, value] of Object.entries(values)) {
        const parts = key.split(".");
        const last = parts.pop() as string;
        let target = result;
        for (const part of parts) {
            const next = Object.hasOwn(target, part) ? target[part] : undefined;
            if (isRecord(next)) target = next;
            else {
                const created: FieldValues = {};
                assign(target, part, created);
                target = created;
            }
        }
        assign(target, last, value);
    }
    return result;
}
