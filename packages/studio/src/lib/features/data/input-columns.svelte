<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    let {
        available,
        selected,
        change,
        disabled,
    }: {
        available: string[];
        selected: string[];
        change: (columns: string[]) => void;
        disabled: boolean;
    } = $props();
</script>

{#if available.length}
    <details class="mt-3 rounded-lg border px-3 py-2 text-sm">
        <summary class="cursor-pointer font-medium">
            Additional input fields{selected.length
                ? " · " + selected.length + " selected"
                : ""}
        </summary>
        <p class="mt-2 text-xs text-muted-foreground">
            Select the fields the model will see alongside the question. Leave
            out private details and anything that reveals the answer.
        </p>
        <div class="mt-2 flex max-h-40 flex-wrap gap-2 overflow-auto">
            {#each available as column (column)}
                {@const active = selected.includes(column)}
                <Button
                    size="sm"
                    variant={active ? "secondary" : "outline"}
                    aria-pressed={active}
                    {disabled}
                    class="max-w-full"
                    onclick={() =>
                        change(
                            active
                                ? selected.filter((c) => c !== column)
                                : [...selected, column],
                        )}
                >
                    <span class="truncate">{active ? "✓ " : "+ "}{column}</span>
                </Button>
            {/each}
        </div>
    </details>
{/if}
