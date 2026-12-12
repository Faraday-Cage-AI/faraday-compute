<script lang="ts">
    import FormFields from "#lib/components/studio/form-fields.svelte";
    import {
        parseFields,
        type FieldSpec,
        type FieldValues,
    } from "#lib/forms/index.ts";

    interface Props {
        fields: readonly FieldSpec[];
        advancedLabel?: string;
        invalid?: readonly string[];
        onvalues?: (values: FieldValues) => void;
    }

    let { fields, advancedLabel, invalid, onvalues }: Props = $props();
    let advancedOpen = $state(false);

    function submit(event: SubmitEvent & { currentTarget: HTMLFormElement }) {
        event.preventDefault();
        onvalues?.(parseFields(new FormData(event.currentTarget), fields));
    }
</script>

<form aria-label="Test form" onsubmit={submit}>
    <FormFields {fields} {advancedLabel} {invalid} bind:advancedOpen />
    <button type="submit">Submit</button>
</form>
<span data-testid="advanced">{advancedOpen ? "open" : "closed"}</span>
