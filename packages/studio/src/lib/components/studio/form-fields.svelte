<!--
    @component
    Renders Studio form fields as native form controls, so that
    `parseFields(new FormData(form), fields)` reads them back. Fields with `advanced: true`
    go in a collapsed section, and fields sharing a `group` render in one fieldset at the
    position of the group's first member. Place it inside a `<form>`.
-->
<script lang="ts">
    import { flushSync } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import { Checkbox } from "#lib/components/ui/checkbox/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import * as Field from "#lib/components/ui/field/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import { Textarea } from "#lib/components/ui/textarea/index.js";
    import { json, labelStatus } from "#lib/format/index.ts";
    import type { FieldOption, FieldSpec } from "#lib/forms/index.ts";
    import { cn } from "#lib/utils.js";

    interface Props {
        /** The fields to render, in order. */
        fields: readonly FieldSpec[];
        /** Text of the trigger that opens the advanced section. */
        advancedLabel?: string;
        /** Whether the advanced section is open. Opens by itself when the browser reports one of its controls invalid. */
        advancedOpen?: boolean;
        /** Names of fields to mark invalid, such as those a 422 response pointed at. */
        invalid?: readonly string[];
        /** Prefix of the control ids. Unique per instance by default. */
        idPrefix?: string;
    }

    let {
        fields,
        advancedLabel = "Advanced settings",
        advancedOpen = $bindable(false),
        invalid = [],
        idPrefix,
    }: Props = $props();

    const uid = $props.id();
    const prefix = $derived(idPrefix ?? uid);

    type Block =
        | { kind: "field"; field: FieldSpec }
        | { kind: "group"; legend: string; fields: FieldSpec[] };

    function blocks(list: readonly FieldSpec[]): Block[] {
        const result: Block[] = [];
        for (const field of list) {
            if (!field.group) {
                result.push({ kind: "field", field });
                continue;
            }
            const group = result.find(
                (block) =>
                    block.kind === "group" && block.legend === field.group,
            );
            if (group?.kind === "group") group.fields.push(field);
            else
                result.push({
                    kind: "group",
                    legend: field.group,
                    fields: [field],
                });
        }
        return result;
    }

    const regular = $derived(blocks(fields.filter((f) => !f.advanced)));
    const advanced = $derived(blocks(fields.filter((f) => f.advanced)));

    let advancedContent = $state<HTMLElement | null>(null);

    const controlId = (field: FieldSpec) =>
        `${prefix}-${fields.indexOf(field)}`;
    const optionValue = (option: FieldOption) =>
        typeof option === "string" ? option : String(option.value);
    const optionLabel = (option: FieldOption) =>
        typeof option === "string" ? labelStatus(option) : option.label;
    const inputType = (field: FieldSpec) =>
        field.type === "number" || field.type === "date" || field.type === "url"
            ? field.type
            : "text";
    const isInvalid = (field: FieldSpec) => invalid.includes(field.name);

    function textValue(field: FieldSpec): string {
        const value = field.value;
        if (value === null || value === undefined) return "";
        return typeof value === "object" ? json(value) : String(value);
    }

    function chosen(field: FieldSpec, option: FieldOption): boolean {
        return (
            Array.isArray(field.value) &&
            field.value.map(String).includes(optionValue(option))
        );
    }

    function describedBy(field: FieldSpec): string | undefined {
        const id = controlId(field);
        const ids = [
            field.required ? "" : `${id}-optional`,
            field.hint ? `${id}-hint` : "",
        ].filter(Boolean);
        return ids.length ? ids.join(" ") : undefined;
    }

    // Native validation focuses the first invalid control after the `invalid` events, so a
    // control in the closed advanced section has to be shown synchronously.
    function revealInvalid(event: Event) {
        if (
            !advancedOpen &&
            event.target instanceof Node &&
            advancedContent?.contains(event.target)
        )
            flushSync(() => (advancedOpen = true));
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
    {#if field.hint}
        <Field.FieldDescription id="{controlId(field)}-hint">
            {field.hint}
        </Field.FieldDescription>
    {/if}
{/snippet}

{#snippet control(field: FieldSpec)}
    {@const id = controlId(field)}
    {#if field.type === "checkbox"}
        <Field.Field
            orientation="horizontal"
            data-invalid={isInvalid(field) || undefined}
        >
            <Checkbox
                {id}
                name={field.name}
                checked={Boolean(field.value)}
                required={field.required}
                readonly={field.readonly}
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
            aria-describedby={field.hint ? `${id}-hint` : undefined}
        >
            <Field.FieldLegend variant="label" class="mb-0">
                {field.label}
            </Field.FieldLegend>
            {@render hint(field)}
            <Field.FieldGroup data-slot="checkbox-group" class="gap-3">
                {#each field.options ?? [] as option, index (index)}
                    <Field.Field orientation="horizontal">
                        <Checkbox
                            id="{id}-{index}"
                            name={field.name}
                            value={optionValue(option)}
                            checked={chosen(field, option)}
                            readonly={field.readonly}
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
        <Field.Field data-invalid={isInvalid(field) || undefined}>
            {@render labelRow(field)}
            {#if field.options}
                <NativeSelect.Root
                    {id}
                    name={field.name}
                    class="w-full"
                    required={field.required}
                    aria-invalid={isInvalid(field) || undefined}
                    aria-describedby={describedBy(field)}
                >
                    {#each field.options as option, index (index)}
                        <NativeSelect.Option
                            value={optionValue(option)}
                            selected={optionValue(option) ===
                                String(field.value ?? "")}
                        >
                            {optionLabel(option)}
                        </NativeSelect.Option>
                    {/each}
                </NativeSelect.Root>
            {:else if field.type === "textarea" || field.type === "json"}
                <Textarea
                    {id}
                    name={field.name}
                    value={textValue(field)}
                    rows={field.rows ?? 4}
                    spellcheck={false}
                    maxlength={field.maxLength}
                    placeholder={field.placeholder}
                    required={field.required}
                    readonly={field.readonly}
                    class={cn(field.type === "json" && "font-mono text-xs")}
                    aria-invalid={isInvalid(field) || undefined}
                    aria-describedby={describedBy(field)}
                />
            {:else}
                <Input
                    {id}
                    name={field.name}
                    type={inputType(field)}
                    value={textValue(field)}
                    min={field.min}
                    max={field.max}
                    step={field.step}
                    pattern={field.pattern}
                    maxlength={field.maxLength}
                    placeholder={field.placeholder}
                    required={field.required}
                    readonly={field.readonly}
                    aria-invalid={isInvalid(field) || undefined}
                    aria-describedby={describedBy(field)}
                />
            {/if}
            {@render hint(field)}
        </Field.Field>
    {/if}
{/snippet}

{#snippet section(list: Block[])}
    {#each list as block, index (index)}
        {#if block.kind === "group"}
            <Field.FieldSet class="gap-3">
                <Field.FieldLegend variant="label" class="mb-0">
                    {block.legend}
                </Field.FieldLegend>
                <Field.FieldGroup class="gap-4">
                    {#each block.fields as field (field.name)}
                        {@render control(field)}
                    {/each}
                </Field.FieldGroup>
            </Field.FieldSet>
        {:else}
            {@render control(block.field)}
        {/if}
    {/each}
{/snippet}

<Field.FieldGroup class="gap-4" oninvalidcapture={revealInvalid}>
    {@render section(regular)}
    {#if advanced.length}
        <Collapsible.Root bind:open={advancedOpen}>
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
                {advancedLabel}
            </Collapsible.Trigger>
            <Collapsible.Content forceMount bind:ref={advancedContent}>
                {#snippet child({ props, open })}
                    <div {...props} hidden={!open} class="pt-3">
                        <Field.FieldGroup class="gap-4">
                            {@render section(advanced)}
                        </Field.FieldGroup>
                    </div>
                {/snippet}
            </Collapsible.Content>
        </Collapsible.Root>
    {/if}
</Field.FieldGroup>
