<script lang="ts">
    let { label, value }: { label: string; value?: string | null } = $props();
    let expanded = $state(false);
</script>

{#if value && value.length > 24}
    <div class="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <code class="text-xs break-all select-all">
            {expanded ? value : value.slice(0, 8) + "…" + value.slice(-6)}
        </code>
        <button
            type="button"
            class="cursor-pointer text-xs text-primary hover:underline"
            aria-expanded={expanded}
            aria-label={(expanded ? "Shorten " : "Show full ") + label}
            onclick={() => (expanded = !expanded)}
        >
            {expanded ? "Shorten" : "Show full"}
        </button>
    </div>
{:else}
    <span class="font-mono text-xs break-all select-all">{value || "—"}</span>
{/if}
