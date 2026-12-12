<script lang="ts">
    import FormFields from "#lib/components/studio/form-fields.svelte";
    import {
        FormState,
        parseFields,
        resolveFields,
        type FieldSpec,
        type FieldUpdate,
        type FieldValues,
        type FormValues,
    } from "#lib/forms/index.ts";

    interface Props {
        fields: readonly FieldSpec[];
        advancedLabel?: string;
        invalid?: readonly string[];
        state?: FormState;
        update?: FieldUpdate;
        onChange?: (name: string, values: FormValues) => void;
        onvalues?: (values: FieldValues) => void;
    }

    let {
        fields,
        advancedLabel,
        invalid,
        state: provided,
        update,
        onChange,
        onvalues,
    }: Props = $props();
    const own = new FormState();
    const form = $derived(provided ?? own);
    const resolved = $derived(resolveFields(fields, form.values, update));
    let advancedOpen = $state(false);

    function submit(event: SubmitEvent & { currentTarget: HTMLFormElement }) {
        event.preventDefault();
        onvalues?.(parseFields(new FormData(event.currentTarget), resolved));
    }
</script>

<form aria-label="Test form" onsubmit={submit}>
    <FormFields
        fields={resolved}
        state={form}
        onChange={(name) => onChange?.(name, form.values)}
        {advancedLabel}
        {invalid}
        bind:advancedOpen
    />
    <button type="submit">Submit</button>
</form>
<span data-testid="advanced">{advancedOpen ? "open" : "closed"}</span>
<pre data-testid="values">{JSON.stringify(form.values)}</pre>
