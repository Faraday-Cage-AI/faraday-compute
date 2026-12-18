import type { Snippet } from "svelte";
import type { FetchFunction } from "#lib/api/fetch.ts";
import type {
    FieldSpec,
    FieldUpdate,
    FieldValues,
    FormKind,
    FormState,
    FormValues,
} from "#lib/forms/index.ts";
import type { StudioPage } from "#lib/navigation.ts";
import type { Timers } from "#lib/polling/registry.ts";

export type PageId = StudioPage["id"];

/** What Studio needs from the browser, replaceable in tests. */
export interface StudioEnvironment {
    fetch: FetchFunction;
    reload(): void;
    assign(url: string): void;
    /** Opens `url` in place of the current page, leaving no history entry. */
    replace(url: string): void;
    online(): boolean;
    /** Offers `blob` to the person as a download named `filename`. */
    save(blob: Blob, filename: string): void;
    timers: Timers;
}

/** The record shown in the detail view. */
export interface Detail {
    /** Identity of the open record, such as "plan:<id>". Late reads compare it before writing. */
    key: string;
    title: string;
    /** The small heading above the title, such as the record type. */
    label: string;
    /** The entry in `#lib/shell/detail-views.ts` that renders the body. */
    view: string;
    /** What that view needs to find its record, such as `{ id }`. */
    params?: Record<string, string>;
}

export interface Notice {
    message: string;
    error: boolean;
    visible: boolean;
}

/** The record a page or detail view acts on, such as `{ type: "managed-run", id }`. */
export type Selected = {
    type: string;
    id?: string;
    [key: string]: unknown;
} | null;

/** A form for the shared form dialog, opened with `studio.openForm`. */
export interface FormRequest {
    title: string;
    description?: string;
    /**
     * Every field the form can show during this opening. Hide fields with `update` and
     * `hidden` rather than leaving them out.
     */
    fields: readonly FieldSpec[];
    /**
     * Keeps the entries between openings, such as a setup draft. Missing entries are
     * seeded from the field defaults when the form opens. A fresh state is used otherwise.
     */
    state?: FormState;
    /**
     * Patches fields from the live values, such as hiding, disabling or narrowing them.
     * It is called inside `$derived`, so it must not write state. It runs again when the
     * values or any other state it reads change, such as a catalog that loads later.
     */
    update?: FieldUpdate;
    /**
     * Called after the person changes a field: a select change, a checkbox or choice
     * toggle, or a text-like field's `change` commit, but not for programmatic writes. It
     * may assign `values.x = ...`. When it returns a promise that rejects, the dialog shows
     * the message and stays open, unless it closed or reopened meanwhile.
     */
    onChange?: (name: string, values: FormValues) => unknown;
    /**
     * Whether submitting is allowed with the live values, such as only once a quote for the
     * current values has arrived. The submit button stays disabled while it returns false.
     * It is called inside `$derived`, so it must not write state. Allowed when left out.
     */
    canSubmit?: (values: FormValues) => boolean;
    /**
     * Text of the submit button, "Save" by default. A function follows the live values; it
     * is called inside `$derived`, so it must not write state.
     */
    submitLabel?: string | ((values: FormValues) => string);
    /** Makes the submit button destructive. */
    danger?: boolean;
    /** Text of the trigger that opens the advanced section. */
    advancedLabel?: string;
    /** Whether the advanced section starts open. */
    advancedOpen?: boolean;
    /** How validation locations map to field names, for forms that need it. */
    kind?: FormKind;
    /**
     * Receives the parsed values and the form. Resolve to close the dialog; reject with an
     * Error, such as an ApiError with `fields`, to show its message and keep the form open.
     */
    onSubmit: (values: FieldValues, form: HTMLFormElement) => unknown;
    /** A two-pane form. The picker renders and submits the first field, alongside the remaining settings. */
    picker?: { content: Snippet<[FormValues]>; heading: string; note: string };
    /** Content above the fields. It receives the live values. */
    before?: Snippet<[FormValues]>;
    /** Content below the fields. It receives the live values. */
    after?: Snippet<[FormValues]>;
    /** Called when the dialog closes, but not when another form replaces it. */
    onClose?: () => void;
}
