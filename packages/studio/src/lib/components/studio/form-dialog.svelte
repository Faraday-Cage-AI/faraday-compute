<!--
    @component
    The generic action dialog: a title, optional description, the fields of a form and
    Cancel and submit buttons. Callers check `studio.requireConnection()` before they open
    it. While open, it counts as an open form for `studio.trackForm()`, which blocks the
    company sign-in reload. Each opening starts from the field defaults with no error.

    Submitting runs native validation, parses the fields with `parseFields` and awaits
    `onSubmit`. While that runs every button is disabled and the dialog cannot be closed.
    Success closes the dialog. A rejection shows the error message in an alert and focuses
    the first field its `fields` issues point at, opening the advanced section first when
    needed.
-->
<script lang="ts">
    import { flushSync, tick, untrack, type Snippet } from "svelte";
    import XIcon from "@lucide/svelte/icons/x";
    import FormFields from "#lib/components/studio/form-fields.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import { Spinner } from "#lib/components/ui/spinner/index.js";
    import {
        firstInvalidField,
        issueFieldName,
        parseFields,
        type FieldIssue,
        type FieldSpec,
        type FieldValues,
        type FormKind,
    } from "#lib/forms/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";

    interface Props {
        /** Whether the dialog is open. The dialog sets it to false when it closes. */
        open?: boolean;
        title: string;
        description?: string;
        fields: readonly FieldSpec[];
        /** Text of the submit button. */
        submitLabel?: string;
        /** Makes the submit button destructive. */
        danger?: boolean;
        /** Text of the trigger that opens the advanced section. */
        advancedLabel?: string;
        /** Whether the advanced section starts open, each time the dialog opens. */
        advancedOpen?: boolean;
        /** How validation locations map to field names, for forms that need it. */
        kind?: FormKind;
        /**
         * Receives the `parseFields` result (nest it with `nestFields` if needed) and the
         * form. Resolve to close the dialog; reject with an Error, such as an ApiError with
         * `fields`, to show its message and keep the dialog open.
         */
        onSubmit: (
            values: FieldValues,
            form: HTMLFormElement,
        ) => unknown | Promise<unknown>;
        /** Content above the fields. */
        before?: Snippet;
        /** Content below the fields. */
        after?: Snippet;
        /** Called after the dialog closes, for any reason. */
        onClose?: () => void;
    }

    let {
        open = $bindable(false),
        title,
        description,
        fields,
        submitLabel = "Save",
        danger = false,
        advancedLabel,
        advancedOpen = false,
        kind,
        onSubmit,
        before,
        after,
        onClose,
    }: Props = $props();

    const studio = useStudio();

    let busy = $state(false);
    let error = $state("");
    let invalid = $state<string[]>([]);
    let advanced = $state(false);
    let opening = $state(0);

    $effect(() => {
        if (!open) return;
        untrack(() => {
            opening++;
            error = "";
            invalid = [];
            advanced = advancedOpen;
        });
        return untrack(() => studio.trackForm());
    });

    let wasOpen = false;
    $effect(() => {
        if (open) wasOpen = true;
        else if (wasOpen) {
            wasOpen = false;
            untrack(() => onClose?.());
        }
    });

    function control(form: HTMLFormElement, name: string): Element | null {
        const item = form.elements.namedItem(name);
        return item instanceof RadioNodeList
            ? ((item[0] as Element | undefined) ?? null)
            : item;
    }

    function disabled(form: HTMLFormElement, name: string): boolean {
        const element = control(form, name);
        return Boolean(
            element && "disabled" in element && element.disabled === true,
        );
    }

    function issues(reason: unknown): readonly FieldIssue[] {
        if (typeof reason !== "object" || reason === null) return [];
        const value = (reason as { fields?: unknown }).fields;
        return Array.isArray(value) ? (value as FieldIssue[]) : [];
    }

    async function submit(
        event: SubmitEvent & { currentTarget: HTMLFormElement },
    ) {
        event.preventDefault();
        if (busy) return;
        const form = event.currentTarget;
        const isDisabled = (name: string) => disabled(form, name);
        busy = true;
        error = "";
        invalid = [];
        try {
            const values = parseFields(new FormData(form), fields, isDisabled);
            await onSubmit(values, form);
            open = false;
        } catch (reason) {
            error = reason instanceof Error ? reason.message : String(reason);
            const found = issues(reason);
            invalid = found.map((issue) => issueFieldName(issue.loc, kind));
            const target = firstInvalidField(found, fields, kind, isDisabled);
            if (target) {
                if (target.advanced) flushSync(() => (advanced = true));
                await tick();
                const element = control(form, target.name);
                if (element instanceof HTMLElement) element.focus();
            }
        } finally {
            busy = false;
        }
    }

    function cancel() {
        if (!busy) open = false;
    }
</script>

<Dialog.Root bind:open>
    <Dialog.Content
        showCloseButton={false}
        escapeKeydownBehavior={busy ? "ignore" : "close"}
        interactOutsideBehavior={busy ? "ignore" : "close"}
        class="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-lg"
    >
        <form class="flex flex-col gap-5" aria-busy={busy} onsubmit={submit}>
            <Dialog.Header class="pr-8">
                <Dialog.Title>{title}</Dialog.Title>
                {#if description}
                    <Dialog.Description>{description}</Dialog.Description>
                {/if}
            </Dialog.Header>
            {#key opening}
                {@render before?.()}
                <FormFields
                    {fields}
                    {advancedLabel}
                    {invalid}
                    bind:advancedOpen={advanced}
                />
                {@render after?.()}
            {/key}
            <p
                role="alert"
                class={cn(
                    "text-sm whitespace-pre-line text-destructive",
                    !error && "hidden",
                )}
            >
                {error}
            </p>
            <Dialog.Footer>
                <Button variant="outline" disabled={busy} onclick={cancel}>
                    Cancel
                </Button>
                <Button
                    type="submit"
                    variant={danger ? "destructive" : "default"}
                    disabled={busy}
                >
                    {#if busy}
                        <Spinner data-icon="inline-start" aria-hidden="true" />
                    {/if}
                    {submitLabel}
                </Button>
            </Dialog.Footer>
            <Button
                variant="ghost"
                size="icon-sm"
                class="absolute top-4 right-4"
                disabled={busy}
                onclick={cancel}
            >
                <XIcon />
                <span class="sr-only">Close</span>
            </Button>
        </form>
    </Dialog.Content>
</Dialog.Root>
