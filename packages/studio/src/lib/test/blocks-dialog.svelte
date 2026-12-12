<script lang="ts">
    import type { ComponentProps } from "svelte";
    import FormDialog from "#lib/components/studio/form-dialog.svelte";

    type Props = Omit<
        ComponentProps<typeof FormDialog>,
        "open" | "before" | "after"
    > & { extra?: boolean };

    let { extra = false, ...rest }: Props = $props();
    let open = $state(false);
</script>

<button type="button" onclick={() => (open = true)}>Open form</button>
<span data-testid="dialog-state">{open ? "open" : "closed"}</span>
{#if extra}
    <FormDialog bind:open {...rest}>
        {#snippet before()}
            <p>Before the fields</p>
        {/snippet}
        {#snippet after()}
            <p>After the fields</p>
        {/snippet}
    </FormDialog>
{:else}
    <FormDialog bind:open {...rest} />
{/if}
