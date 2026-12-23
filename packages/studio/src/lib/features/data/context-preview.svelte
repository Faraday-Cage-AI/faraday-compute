<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    let {
        rows,
    }: { rows: { row: number; prompt: string; matchedRow?: number }[] } =
        $props();
    let index = $state(0);
</script>

<div class="space-y-3 rounded-lg border p-3">
    <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs text-muted-foreground">
            {#if rows[index].matchedRow}
                Request row {rows[index].row} · Context row {rows[index]
                    .matchedRow}
            {:else}
                Row {rows[index].row}
            {/if}
            · {index + 1} of {rows.length}
        </span>
        <div class="flex gap-1">
            <Button
                size="sm"
                variant="outline"
                disabled={index === 0}
                onclick={() => index--}
            >
                Previous
            </Button>
            <Button
                size="sm"
                variant="outline"
                disabled={index + 1 >= rows.length}
                onclick={() => index++}
            >
                Next
            </Button>
        </div>
    </div>
    <p
        aria-live="polite"
        dir="auto"
        class="max-h-56 overflow-y-auto [overflow-wrap:anywhere] whitespace-pre-wrap"
    >
        {rows[index].prompt}
    </p>
</div>
