export type FieldType =
    | "text"
    | "number"
    | "date"
    | "url"
    | "checkbox"
    | "choices"
    | "textarea"
    | "json"
    /** A paragraph of text, the field's `label`. Never submitted. */
    | "note";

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
    /** Rendered disabled and left out of the submitted values. */
    disabled?: boolean;
    /** Not rendered or submitted. Its value is kept and shown again when it returns. */
    hidden?: boolean;
    /**
     * Announces changes to the hint, or to a note's text, as a polite live region. The
     * hint element is rendered even while empty, so that later text is announced.
     */
    live?: boolean;
    /** Notify onChange as a number is edited so a debounced estimate can refresh before blur. */
    notifyOnInput?: boolean;
    /**
     * Puts the field in a collapsed section. `true` is the form's main advanced section;
     * a string is a separate section with that label. A grouped field's section is nested
     * at the end of its group's fieldset.
     */
    advanced?: boolean | string;
    hint?: string;
    placeholder?: string;
    min?: number | string;
    max?: number | string;
    step?: number | string;
    pattern?: string;
    /** Only format guidance belongs in the browser pattern validation prompt. */
    patternHint?: string;
    maxLength?: number;
    /** Textarea and JSON rows. Defaults to 4. */
    rows?: number;
    /** Legend of the fieldset the field is grouped under. */
    group?: string;
}

/** Changes to a field that can follow the form's values. */
export type FieldPatch = Partial<
    Omit<FieldSpec, "name" | "type" | "value" | "group" | "advanced">
>;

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
