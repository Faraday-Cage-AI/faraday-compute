<!--
    @component
    The shared form dialog. It shows the form `studio.openForm` set and clears it when the
    dialog closes. The app shell mounts it once.
-->
<script lang="ts">
    import FormDialog from "#lib/components/studio/form-dialog.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import type { FormRequest } from "#lib/state/types.ts";

    const studio = useStudio();

    function closed(request: FormRequest) {
        studio.closeForm(request);
        request.onClose?.();
    }
</script>

{#if studio.form}
    {@const request = studio.form}
    <!-- A replacing request remounts the dialog, so it starts from that form's defaults. -->
    {#key request}
        <FormDialog
            open
            title={request.title}
            description={request.description}
            fields={request.fields}
            picker={request.picker}
            state={request.state}
            update={request.update}
            onChange={request.onChange}
            canSubmit={request.canSubmit}
            submitLabel={request.submitLabel}
            danger={request.danger}
            advancedLabel={request.advancedLabel}
            advancedOpen={request.advancedOpen}
            kind={request.kind}
            onSubmit={request.onSubmit}
            before={request.before}
            after={request.after}
            onClose={() => closed(request)}
        />
    {/key}
{/if}
