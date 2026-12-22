<!--
    @component
    The generic action dialog: a title, optional description, the fields of a form and
    Cancel and submit buttons. A `danger` form opens as an alert dialog with a destructive
    submit button, and an outside click does not close it. Callers check `studio.requireConnection()` before they open
    it. While open, it counts as an open form for `studio.trackForm()`, which blocks the
    company sign-in reload. Each opening starts with no error, from the field defaults or,
    when `state` is given, from the entries it kept, seeding only the missing ones.

    `update` patches the fields from the live values, and `onChange` runs after the person
    changes a field. When the promise `onChange` returns rejects, its message shows in the
    alert while the same opening lasts. `canSubmit` keeps the submit button disabled while
    it returns false for the live values.

    Submitting runs native validation, parses the patched fields with `parseFields` and
    awaits `onSubmit`. While that runs every button is disabled and the dialog cannot be
    closed. Success closes the dialog. A rejection shows the error message in an alert and
    focuses the first shown field its `fields` issues point at, opening its collapsed
    section first when needed.
-->
<script lang="ts">
    import { tick, untrack, type Snippet } from "svelte";
    import type { FormRequest } from "#lib/state/types.ts";
    import ArrowRight from "@lucide/svelte/icons/arrow-right";
    import XIcon from "@lucide/svelte/icons/x";
    import FormFields from "#lib/components/studio/form-fields.svelte";
    import * as AlertDialog from "#lib/components/ui/alert-dialog/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import { Spinner } from "#lib/components/ui/spinner/index.js";
    import {
        firstInvalidField,
        FormState,
        issueFieldName,
        parseFields,
        resolveFields,
        type FieldIssue,
        type FieldSpec,
        type FieldUpdate,
        type FieldValues,
        type FormKind,
        type FormValues,
    } from "#lib/forms/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";

    interface Props {
        /** Whether the dialog is open. The dialog sets it to false when it closes. */
        open?: boolean;
        title: string;
        description?: string;
        /** Every field the form can show. Hide fields with `update` rather than leaving them out. */
        fields: readonly FieldSpec[];
        picker?: FormRequest["picker"];
        /** Keeps the entries between openings. Each opening uses a fresh state otherwise. */
        state?: FormState;
        /** Patches the fields from the live values. It must not write state. */
        update?: FieldUpdate;
        /**
         * Called after the person changes a field, not for programmatic writes. It may
         * assign to `values`. A rejected promise shows its message in the alert.
         */
        onChange?: (name: string, values: FormValues) => unknown;
        /** Whether submitting is allowed with the live values. It must not write state. */
        canSubmit?: (values: FormValues) => boolean;
        /** Text of the submit button. */
        submitLabel?: string | ((values: FormValues) => string);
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
        /** Content above the fields. It receives the live values. */
        before?: Snippet<[FormValues]>;
        /** Content below the fields. It receives the live values. */
        after?: Snippet<[FormValues]>;
        /** Called after the dialog closes, for any reason. */
        onClose?: () => void;
    }

    let {
        open = $bindable(false),
        title,
        description,
        fields,
        picker,
        state: provided,
        update,
        onChange,
        canSubmit,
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
    let current = $state.raw(new FormState());
    let formFields = $state<ReturnType<typeof FormFields>>();

    const resolved = $derived(resolveFields(fields, current.values, update));
    const submittable = $derived(!canSubmit || canSubmit(current.values));
    const submitText = $derived(
        typeof submitLabel === "function"
            ? submitLabel(current.values)
            : submitLabel,
    );

    // A pre effect, so that the opening's fields first render with its own state.
    $effect.pre(() => {
        if (!open) return;
        untrack(() => {
            current = provided ?? new FormState();
            current.seed(fields);
        });
    });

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

    const message = (reason: unknown) =>
        reason instanceof Error ? reason.message : String(reason);

    function changed(name: string) {
        if (!onChange) return;
        const at = opening;
        const report = (reason: unknown) => {
            if (open && opening === at) error = message(reason);
        };
        try {
            Promise.resolve(onChange(name, current.values)).catch(report);
        } catch (reason) {
            report(reason);
        }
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
        if (busy || !submittable) return;
        const form = event.currentTarget;
        const isDisabled = (name: string) => disabled(form, name);
        busy = true;
        error = "";
        invalid = [];
        try {
            const values = parseFields(
                new FormData(form),
                resolved,
                isDisabled,
            );
            if ((await onSubmit(values, form)) !== FormState.keepOpen)
                open = false;
        } catch (reason) {
            error = message(reason);
            const found = issues(reason);
            invalid = found.map((issue) => issueFieldName(issue.loc, kind));
            const target = firstInvalidField(found, resolved, kind, isDisabled);
            if (target && formFields?.reveal(target.name)) {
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

{#snippet body()}
    <form
        class="flex min-h-0 min-w-0 flex-col"
        aria-busy={busy}
        onsubmit={submit}
    >
        <div
            class="max-h-[30dvh] shrink-0 overflow-y-auto px-5 pt-6 pb-5 sm:px-7"
        >
            <Dialog.Header class="pr-8">
                {#if danger}
                    <AlertDialog.Title class="text-base leading-none">
                        {title}
                    </AlertDialog.Title>
                    {#if description}
                        <AlertDialog.Description class="text-pretty">
                            {description}
                        </AlertDialog.Description>
                    {/if}
                {:else}
                    <Dialog.Title class="wrap-anywhere">{title}</Dialog.Title>
                    {#if description}
                        <Dialog.Description>{description}</Dialog.Description>
                    {/if}
                {/if}
            </Dialog.Header>
        </div>
        {#key opening}
            <div
                class={cn(
                    "min-h-0 overflow-y-auto overscroll-contain",
                    picker
                        ? "grid border-y sm:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]"
                        : "flex flex-col gap-5 px-5 py-1 sm:px-7",
                )}
            >
                {#if picker}
                    <div
                        class="min-w-0 px-5 py-5 sm:top-0 sm:self-start lg:px-7 sm:[@media(min-height:600px)]:sticky"
                    >
                        {@render picker.content(current.values)}
                    </div>
                {/if}
                <div
                    class={cn(
                        "flex min-w-0 flex-col gap-4",
                        picker &&
                            "border-t bg-[#f8f8f5] px-5 py-5 sm:border-t-0 sm:border-l lg:px-7",
                    )}
                >
                    {#if picker}
                        <h3 class="font-medium wrap-anywhere">
                            {picker.heading}
                        </h3>
                    {/if}
                    {@render before?.(current.values)}
                    <FormFields
                        bind:this={formFields}
                        fields={picker ? resolved.slice(1) : resolved}
                        state={current}
                        onChange={changed}
                        {advancedLabel}
                        {invalid}
                        bind:advancedOpen={advanced}
                    />
                    {@render after?.(current.values)}
                </div>
            </div>
        {/key}
        <p
            role="alert"
            class={cn(
                "max-h-[18dvh] shrink-0 overflow-y-auto px-5 pt-3 text-sm whitespace-pre-line text-destructive sm:px-7",
                !error && "hidden",
            )}
        >
            {error}
        </p>
        <Dialog.Footer
            class={cn(
                "shrink-0 flex-wrap items-center justify-end px-5 py-5 max-sm:flex-row sm:px-7",
                !picker && "border-t border-border/65",
            )}
        >
            {#if picker}
                <span
                    class="mr-auto min-w-0 basis-full text-xs text-muted-foreground sm:flex-1"
                >
                    {picker.note}
                </span>
            {/if}
            <Button variant="outline" disabled={busy} onclick={cancel}>
                Cancel
            </Button>
            <Button
                type="submit"
                variant={danger ? "destructive" : "default"}
                disabled={busy || !submittable}
            >
                {#if busy}
                    <Spinner data-icon="inline-start" aria-hidden="true" />
                {/if}
                {submitText}
                {#if picker && !busy}<ArrowRight data-icon="inline-end" />{/if}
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
{/snippet}

<!-- A destructive form needs an explicit answer, so an outside click does not close it. -->
{#if danger}
    <AlertDialog.Root bind:open>
        <AlertDialog.Content
            escapeKeydownBehavior={busy ? "ignore" : "close"}
            class="max-h-[calc(100dvh-2rem)] grid-rows-[minmax(0,1fr)] overflow-hidden p-0 text-sm data-[size=default]:max-w-[calc(100%_-_2rem)]"
        >
            {@render body()}
        </AlertDialog.Content>
    </AlertDialog.Root>
{:else}
    <Dialog.Root bind:open>
        <Dialog.Content
            showCloseButton={false}
            escapeKeydownBehavior={busy ? "ignore" : "close"}
            interactOutsideBehavior={busy ? "ignore" : "close"}
            class={cn(
                "max-h-[calc(100dvh-2rem)] grid-rows-[minmax(0,1fr)] overflow-hidden p-0",
                picker ? "sm:max-w-[min(58rem,100vw-2rem)]" : "sm:max-w-lg",
            )}
        >
            {@render body()}
        </Dialog.Content>
    </Dialog.Root>
{/if}
