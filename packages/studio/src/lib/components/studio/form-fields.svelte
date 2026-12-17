<!--
    @component
    Renders Studio form fields as native form controls, so that
    `parseFields(new FormData(form), fields)` reads them back. The controls follow
    `state.values`, and writing a value there updates its control.

    Fields sharing a `group` render in one fieldset at the position of the group's first
    member. Fields with `advanced: true` go in the collapsed main section after the other
    fields, and those with a string `advanced` in a collapsed section with that label. A
    grouped field's section is nested at the end of its group's fieldset. Hidden fields,
    and groups or sections with no shown field, are not rendered.

    A shown select whose options do not include its value switches to its first option,
    as a browser select does. Place it inside a `<form>`.
-->
<script lang="ts">
    import { flushSync, untrack } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import { Checkbox } from "#lib/components/ui/checkbox/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import * as Field from "#lib/components/ui/field/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import { Textarea } from "#lib/components/ui/textarea/index.js";
    import { labelStatus } from "#lib/format/index.ts";
    import {
        FormState,
        initialValue,
        type FieldOption,
        type FieldSpec,
        type FormValue,
    } from "#lib/forms/index.ts";
    import { cn } from "#lib/utils.js";

    interface Props {
        /** Every field of the form, in order, with any patches already merged in. */
        fields: readonly FieldSpec[];
        /** The values of the controls. The component keeps its own when it is left out. */
        state?: FormState;
        /**
         * Called after the person changes a field: a select change, a checkbox or choice
         * toggle, or a text-like field's `change` commit. The new value is already in
         * `state.values`.
         */
        onChange?: (name: string) => void;
        /** Text of the trigger that opens the main advanced section. */
        advancedLabel?: string;
        /** Whether the main advanced section is open. Opens by itself when the browser reports one of its controls invalid. */
        advancedOpen?: boolean;
        /** Names of fields to mark invalid, such as those a 422 response pointed at. */
        invalid?: readonly string[];
        /** Prefix of the control ids. Unique per instance by default. */
        idPrefix?: string;
    }

    let {
        fields,
        state: provided,
        onChange,
        advancedLabel = "Advanced settings",
        advancedOpen = $bindable(false),
        invalid = [],
        idPrefix,
    }: Props = $props();

    const uid = $props.id();
    const prefix = $derived(idPrefix ?? uid);
    const own = new FormState();
    const form = $derived(provided ?? own);

    $effect.pre(() => {
        const list = fields;
        const target = form;
        untrack(() => target.seed(list));
    });

    const MAIN = "main";

    interface Section {
        key: string;
        label: string;
        fields: FieldSpec[];
    }

    type Block =
        | { kind: "field"; key: string; field: FieldSpec }
        | {
              kind: "group";
              key: string;
              legend: string;
              fields: FieldSpec[];
              sections: Section[];
          };

    function sectionLabel(field: FieldSpec): string | undefined {
        if (!field.advanced) return undefined;
        return field.advanced === true ? advancedLabel : field.advanced;
    }

    function sectionKey(field: FieldSpec): string | null {
        const label = sectionLabel(field);
        if (label === undefined) return null;
        if (field.group) return JSON.stringify(["group", field.group, label]);
        return field.advanced === true
            ? MAIN
            : JSON.stringify(["section", label]);
    }

    function add(sections: Section[], field: FieldSpec) {
        const key = sectionKey(field) as string;
        const found = sections.find((s) => s.key === key);
        if (found) found.fields.push(field);
        else
            sections.push({
                key,
                label: sectionLabel(field) as string,
                fields: [field],
            });
    }

    function layout(list: readonly FieldSpec[]) {
        const blocks: Block[] = [];
        const main: FieldSpec[] = [];
        const sections: Section[] = [];
        for (const field of list) {
            let group: Extract<Block, { kind: "group" }> | undefined;
            if (field.group) {
                const key = `group:${field.group}`;
                const found = blocks.find((b) => b.key === key);
                if (found?.kind === "group") group = found;
                else {
                    group = {
                        kind: "group",
                        key,
                        legend: field.group,
                        fields: [],
                        sections: [],
                    };
                    blocks.push(group);
                }
            }
            if (field.hidden) continue;
            const key = sectionKey(field);
            if (group) {
                if (key === null) group.fields.push(field);
                else add(group.sections, field);
            } else if (key === null)
                blocks.push({
                    kind: "field",
                    key: `field:${field.name}`,
                    field,
                });
            else if (key === MAIN) main.push(field);
            else add(sections, field);
        }
        return {
            blocks: blocks.filter(
                (b) =>
                    b.kind === "field" || b.fields.length || b.sections.length,
            ),
            main,
            sections,
        };
    }

    const view = $derived(layout(fields));
    const indexes = $derived(new Map(fields.map((f, i) => [f.name, i])));

    let opens = $state<Record<string, boolean>>({});

    const isSelect = (field: FieldSpec) =>
        field.options !== undefined &&
        field.type !== "checkbox" &&
        field.type !== "choices";
    const controlId = (field: FieldSpec) =>
        `${prefix}-${indexes.get(field.name) ?? 0}`;
    const optionValue = (option: FieldOption) =>
        typeof option === "string" ? option : String(option.value);
    const optionLabel = (option: FieldOption) =>
        typeof option === "string" ? labelStatus(option) : option.label;
    const inputType = (field: FieldSpec) =>
        field.type === "number" || field.type === "date" || field.type === "url"
            ? field.type
            : "text";
    const isInvalid = (field: FieldSpec) => invalid.includes(field.name);

    $effect(() => {
        for (const field of fields) {
            if (field.hidden || !isSelect(field) || !field.options?.length)
                continue;
            const allowed = field.options.map(optionValue);
            if (!allowed.includes(textValue(field)))
                form.values[field.name] = allowed[0];
        }
    });

    function valueOf(field: FieldSpec): FormValue {
        const value = form.values[field.name];
        return value === undefined ? initialValue(field) : value;
    }

    function set(field: FieldSpec, value: FormValue) {
        form.values[field.name] = value;
    }

    function textValue(field: FieldSpec): string {
        const value = valueOf(field);
        if (value === null) return "";
        return Array.isArray(value) ? value.join(",") : String(value);
    }

    function numberValue(field: FieldSpec): number | null {
        const value = valueOf(field);
        if (typeof value !== "number" && typeof value !== "string") return null;
        if (value === "") return null;
        const number = Number(value);
        return Number.isNaN(number) ? null : number;
    }

    // A number input keeps the value Svelte gives it: converting it to a string would make
    // Svelte rewrite the focused input, turning a typed "0.50" into "0.5".
    function inputValue(field: FieldSpec): string | number | null {
        return field.type === "number" ? numberValue(field) : textValue(field);
    }

    function setInput(field: FieldSpec, value: unknown) {
        if (field.type === "number") {
            const next = typeof value === "number" ? value : null;
            const notify = field.notifyOnInput && valueOf(field) !== next;
            set(field, next);
            if (notify) changed(field);
        } else
            set(
                field,
                value === null || value === undefined ? "" : String(value),
            );
    }

    function chosen(field: FieldSpec, option: FieldOption): boolean {
        const value = valueOf(field);
        return Array.isArray(value) && value.includes(optionValue(option));
    }

    function toggle(field: FieldSpec, option: FieldOption, checked: boolean) {
        const value = valueOf(field);
        const list: readonly string[] = Array.isArray(value) ? value : [];
        const target = optionValue(option);
        set(
            field,
            (field.options ?? [])
                .map(optionValue)
                .filter((v) => (v === target ? checked : list.includes(v))),
        );
    }

    function changed(field: FieldSpec) {
        onChange?.(field.name);
    }

    function describedBy(field: FieldSpec): string | undefined {
        const id = controlId(field);
        const ids = [
            field.required ? "" : `${id}-optional`,
            field.hint ? `${id}-hint` : "",
        ].filter(Boolean);
        return ids.length ? ids.join(" ") : undefined;
    }

    /**
     * Opens, synchronously, every closed section holding the field, so that it can be
     * focused. Returns whether the field is rendered.
     */
    export function reveal(name: string): boolean {
        const field = fields.find((f) => f.name === name);
        if (!field || field.hidden || field.type === "note") return false;
        const key = sectionKey(field);
        if (key === MAIN) {
            if (!advancedOpen) flushSync(() => (advancedOpen = true));
        } else if (key !== null && !opens[key])
            flushSync(() => (opens[key] = true));
        return true;
    }

    // Native validation focuses the first invalid control after the `invalid` events, so a
    // control in a closed section has to be shown synchronously.
    function revealInvalid(event: Event) {
        const name = (event.target as { name?: unknown } | null)?.name;
        if (typeof name === "string") reveal(name);
    }
</script>

{#snippet labelRow(field: FieldSpec)}
    <div class="flex items-baseline justify-between gap-2">
        <Field.FieldLabel for={controlId(field)}>
            {field.label}
        </Field.FieldLabel>
        {#if !field.required}
            <span
                id="{controlId(field)}-optional"
                class="text-xs text-muted-foreground"
            >
                Optional
            </span>
        {/if}
    </div>
{/snippet}

{#snippet hint(field: FieldSpec)}
    {#if field.hint || field.live}
        <Field.FieldDescription
            id="{controlId(field)}-hint"
            role={field.live ? "status" : undefined}
        >
            {field.hint ?? ""}
        </Field.FieldDescription>
    {/if}
{/snippet}

{#snippet control(field: FieldSpec)}
    {@const id = controlId(field)}
    {#if field.type === "note"}
        <p
            {id}
            class="text-sm text-muted-foreground"
            role={field.live ? "status" : undefined}
        >
            {field.label}
        </p>
    {:else if field.type === "checkbox"}
        <Field.Field
            orientation="horizontal"
            data-invalid={isInvalid(field) || undefined}
            data-disabled={field.disabled || undefined}
        >
            <Checkbox
                {id}
                name={field.name}
                bind:checked={
                    () => Boolean(valueOf(field)), (v) => set(field, v)
                }
                onCheckedChange={(v) => {
                    set(field, v);
                    changed(field);
                }}
                required={field.required}
                readonly={field.readonly}
                disabled={field.disabled}
                aria-invalid={isInvalid(field) || undefined}
                aria-describedby={field.hint ? `${id}-hint` : undefined}
            />
            <Field.FieldContent>
                <Field.FieldLabel for={id} class="font-normal">
                    {field.label}
                </Field.FieldLabel>
                {@render hint(field)}
            </Field.FieldContent>
        </Field.Field>
    {:else if field.type === "choices"}
        <Field.FieldSet
            class="gap-3"
            data-invalid={isInvalid(field) || undefined}
            data-disabled={field.disabled || undefined}
            aria-describedby={field.hint ? `${id}-hint` : undefined}
        >
            <Field.FieldLegend variant="label" class="mb-0">
                {field.label}
            </Field.FieldLegend>
            {@render hint(field)}
            <Field.FieldGroup data-slot="checkbox-group" class="gap-3">
                {#each field.options ?? [] as option, index (index)}
                    <Field.Field
                        orientation="horizontal"
                        data-disabled={field.disabled || undefined}
                    >
                        <Checkbox
                            id="{id}-{index}"
                            name={field.name}
                            value={optionValue(option)}
                            bind:checked={
                                () => chosen(field, option),
                                (v) => toggle(field, option, v)
                            }
                            onCheckedChange={(v) => {
                                toggle(field, option, v);
                                changed(field);
                            }}
                            readonly={field.readonly}
                            disabled={field.disabled}
                            aria-invalid={isInvalid(field) || undefined}
                        />
                        <Field.FieldLabel
                            for="{id}-{index}"
                            class="font-normal"
                        >
                            {optionLabel(option)}
                        </Field.FieldLabel>
                    </Field.Field>
                {/each}
            </Field.FieldGroup>
        </Field.FieldSet>
    {:else}
        <Field.Field
            data-invalid={isInvalid(field) || undefined}
            data-disabled={field.disabled || undefined}
        >
            {@render labelRow(field)}
            {#if isSelect(field)}
                <NativeSelect.Root
                    {id}
                    name={field.name}
                    class="w-full"
                    bind:value={
                        () => textValue(field), (v) => setInput(field, v)
                    }
                    onchange={(event) => {
                        set(field, event.currentTarget.value);
                        changed(field);
                    }}
                    required={field.required}
                    disabled={field.disabled}
                    aria-invalid={isInvalid(field) || undefined}
                    aria-describedby={describedBy(field)}
                >
                    {#each field.options ?? [] as option, index (index)}
                        <NativeSelect.Option value={optionValue(option)}>
                            {optionLabel(option)}
                        </NativeSelect.Option>
                    {/each}
                </NativeSelect.Root>
            {:else if field.type === "textarea" || field.type === "json"}
                <Textarea
                    {id}
                    name={field.name}
                    bind:value={
                        () => textValue(field), (v) => setInput(field, v)
                    }
                    onchange={() => changed(field)}
                    rows={field.rows ?? 4}
                    spellcheck={false}
                    maxlength={field.maxLength}
                    placeholder={field.placeholder}
                    required={field.required}
                    readonly={field.readonly}
                    disabled={field.disabled}
                    class={cn(field.type === "json" && "font-mono text-xs")}
                    aria-invalid={isInvalid(field) || undefined}
                    aria-describedby={describedBy(field)}
                />
            {:else}
                <Input
                    {id}
                    name={field.name}
                    type={inputType(field)}
                    bind:value={
                        () => inputValue(field), (v) => setInput(field, v)
                    }
                    onchange={field.type === "number" && field.notifyOnInput
                        ? undefined
                        : () => changed(field)}
                    min={field.min}
                    max={field.max}
                    step={field.step}
                    pattern={field.pattern}
                    title={field.pattern ? field.patternHint : undefined}
                    maxlength={field.maxLength}
                    placeholder={field.placeholder}
                    required={field.required}
                    readonly={field.readonly}
                    disabled={field.disabled}
                    aria-invalid={isInvalid(field) || undefined}
                    aria-describedby={describedBy(field)}
                />
            {/if}
            {@render hint(field)}
        </Field.Field>
    {/if}
{/snippet}

{#snippet sectionBody(label: string, list: readonly FieldSpec[])}
    <Collapsible.Trigger
        class={cn(
            buttonVariants({ variant: "ghost", size: "sm" }),
            "group/advanced -ml-2.5",
        )}
    >
        <ChevronRightIcon
            data-icon="inline-start"
            class="transition-transform group-data-[state=open]/advanced:rotate-90"
        />
        {label}
    </Collapsible.Trigger>
    <Collapsible.Content forceMount>
        {#snippet child({ props, open })}
            <div {...props} hidden={!open} class="pt-3">
                <Field.FieldGroup class="gap-4">
                    {#each list as field (field.name)}
                        {@render control(field)}
                    {/each}
                </Field.FieldGroup>
            </div>
        {/snippet}
    </Collapsible.Content>
{/snippet}

{#snippet sections(list: readonly Section[])}
    {#each list as section (section.key)}
        <Collapsible.Root
            bind:open={
                () => opens[section.key] ?? false,
                (v) => (opens[section.key] = v)
            }
        >
            {@render sectionBody(section.label, section.fields)}
        </Collapsible.Root>
    {/each}
{/snippet}

<Field.FieldGroup class="gap-4" oninvalidcapture={revealInvalid}>
    {#each view.blocks as block (block.key)}
        {#if block.kind === "group"}
            <Field.FieldSet class="gap-3">
                <Field.FieldLegend variant="label" class="mb-0">
                    {block.legend}
                </Field.FieldLegend>
                {#if block.fields.length}
                    <Field.FieldGroup class="gap-4">
                        {#each block.fields as field (field.name)}
                            {@render control(field)}
                        {/each}
                    </Field.FieldGroup>
                {/if}
                {@render sections(block.sections)}
            </Field.FieldSet>
        {:else}
            {@render control(block.field)}
        {/if}
    {/each}
    {#if view.main.length}
        <Collapsible.Root bind:open={advancedOpen}>
            {@render sectionBody(advancedLabel, view.main)}
        </Collapsible.Root>
    {/if}
    {@render sections(view.sections)}
</Field.FieldGroup>
