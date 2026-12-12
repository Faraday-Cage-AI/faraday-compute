<!--
    @component
    One term and value of a KeyValues list. Pass `value` for plain text (empty values
    show "—") or `children` for richer content such as a badge or link.
-->
<script lang="ts">
    import type { Snippet } from "svelte";

    interface Props {
        label: string;
        value?: string | number | null;
        children?: Snippet;
    }

    let { label, value, children }: Props = $props();
</script>

<dt class="text-muted-foreground">{label}</dt>
<dd class="min-w-0 break-words">
    {#if children}
        {@render children()}
    {:else}
        {value === null || value === undefined || value === "" ? "—" : value}
    {/if}
</dd>
