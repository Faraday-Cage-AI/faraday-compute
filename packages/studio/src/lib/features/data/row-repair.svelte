<script lang="ts">
    import { untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { editableCell, type InputRow } from "./upload.ts";

    let {
        row,
        columns,
        apply,
        cancel,
    }: {
        row: InputRow;
        columns: string[];
        apply: (patch: Record<string, string>) => void;
        cancel: () => void;
    } = $props();
    let values = $state(
        untrack(() => columns.map((c) => editableCell(row, c))),
    );
</script>

<section
    data-row-repair
    class="mt-3 space-y-3 rounded-lg border bg-muted/25 p-3 text-sm"
    aria-label="Edit row"
>
    <div>
        <h3 class="font-semibold">Edit row {row.row}</h3>
        <p class="mt-1 text-xs text-muted-foreground">
            Flagged values are hidden. Enter the corrected values here. Your
            file stays unchanged.
        </p>
    </div>
    {#each columns as column, i (column)}
        <label class="block font-medium wrap-anywhere">
            {column}
            <textarea
                class="mt-1 block w-full rounded-md border bg-background p-2 font-normal"
                rows={i === 0 ? 3 : 1}
                autocomplete="off"
                spellcheck="false"
                bind:value={values[i]}></textarea>
        </label>
    {/each}
    <div class="flex flex-wrap gap-2">
        <Button
            size="sm"
            onclick={() =>
                apply(
                    Object.fromEntries(columns.map((k, i) => [k, values[i]])),
                )}
        >
            Apply and recheck
        </Button>
        <Button size="sm" variant="ghost" onclick={cancel}>Cancel edit</Button>
    </div>
</section>
