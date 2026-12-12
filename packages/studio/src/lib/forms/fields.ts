export type FieldType =
    | "text"
    | "number"
    | "date"
    | "url"
    | "checkbox"
    | "choices"
    | "textarea"
    | "json";

export type FieldOption = string | { value: string | number; label: string };

export type FieldValue =
    | string
    | number
    | boolean
    | null
    | readonly (string | number)[]
    | { readonly [key: string]: unknown };

export interface FieldSpec {
    /** Form control name. Dotted names can be nested with nestFields. */
    name: string;
    label: string;
    /** Defaults to "text". A field with options and no "choices" type is a select. */
    type?: FieldType;
    /** Initial value. "choices" takes the selected option values; "json" takes an object. */
    value?: FieldValue;
    required?: boolean;
    readonly?: boolean;
    /** Select options, or the checkboxes of a "choices" field. String options are shown through labelStatus. */
    options?: readonly FieldOption[];
    /** Shown in the form's collapsed advanced section. */
    advanced?: boolean;
    hint?: string;
    placeholder?: string;
    min?: number | string;
    max?: number | string;
    step?: number | string;
    pattern?: string;
    maxLength?: number;
    /** Textarea and JSON rows. Defaults to 4. */
    rows?: number;
    /** Legend of the fieldset the field is grouped under. */
    group?: string;
}

export const slugField = (
    name: string,
    label: string,
    value = "",
): FieldSpec => ({
    name,
    label,
    value,
    required: true,
    pattern: "[a-z][a-z0-9-]{0,62}",
});

export const scopeField: FieldSpec = {
    name: "scope",
    label: "Scope",
    type: "json",
    value: {},
    required: true,
    hint: 'Explicit key/value pairs, for example {"site":"plant-a"}. No wildcards.',
};

export const reviewerField: FieldSpec = {
    name: "reviewer",
    label: "Reviewer",
    required: true,
    maxLength: 160,
};

export const confirmation = (label: string): FieldSpec => ({
    name: "confirmed",
    label,
    type: "checkbox",
    required: true,
});
