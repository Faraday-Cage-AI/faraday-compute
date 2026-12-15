<script lang="ts">
    // Only for fields composed in this tab or checked by the boundary recipe.
    let { input, original }: { input: string; original?: string } = $props();
    function fields(text: string): Record<string, string> | null {
        try {
            const value = JSON.parse(text);
            return value &&
                typeof value === "object" &&
                !Array.isArray(value) &&
                Object.values(value).every((x) => typeof x === "string")
                ? value
                : null;
        } catch {
            return null;
        }
    }
    const before = $derived(original ? fields(original) : null);
    const after = $derived(fields(input));
</script>

{#if after}
    <span class="flex flex-wrap items-start gap-x-5 gap-y-2">
        {#each Object.keys(before ?? after) as name (name)}
            <span class="max-w-full min-w-0">
                <span class="block text-xs text-muted-foreground">{name}</span>
                <span
                    class="mt-0.5 block font-medium wrap-anywhere whitespace-pre-wrap tabular-nums"
                >
                    {#if before && before[name] !== after[name]}<span
                            class="text-muted-foreground"
                        >
                            {before[name]} →
                        </span><strong class="text-primary">
                            {after[name]}
                        </strong>{:else}{after[name]}{/if}
                </span>
            </span>
        {/each}
    </span>
{:else}
    {input}
{/if}
