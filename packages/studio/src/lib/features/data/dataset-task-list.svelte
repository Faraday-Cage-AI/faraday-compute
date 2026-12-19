<script lang="ts">
    import Identifier from "#lib/components/studio/identifier.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { labelStatus } from "#lib/format/index.ts";

    let {
        label,
        rows,
        repeated,
    }: {
        label: string;
        rows: {
            task_id: string;
            repetition: number;
            before: string;
            after: string;
        }[];
        repeated: boolean;
    } = $props();

    const size = 6;
    let start = $state(0);
    const end = $derived(Math.min(start + size, rows.length));
</script>

<details class="min-w-0 rounded-md border bg-background px-2">
    <summary class="cursor-pointer py-1.5">{label} ({rows.length})</summary>
    {#if rows.length > size}
        <div
            class="flex flex-wrap items-center justify-between gap-1 border-t py-1.5"
        >
            <span class="text-xs text-muted-foreground tabular-nums">
                {start + 1 === end ? end : start + 1 + "–" + end} of {rows.length}
            </span>
            <div class="flex gap-1">
                <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    aria-label={"Previous page (" + label + ")"}
                    disabled={!start}
                    onclick={() => (start -= size)}
                >
                    Previous
                </Button>
                <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    aria-label={"Next page (" + label + ")"}
                    disabled={end === rows.length}
                    onclick={() => (start += size)}
                >
                    Next
                </Button>
            </div>
        </div>
    {/if}
    <ul aria-label={label + " tasks"} class="divide-y pb-1 text-xs">
        {#each rows.slice(start, end) as row, index (row.task_id + ":" + row.repetition)}
            <li
                class="flex min-w-0 flex-wrap items-center justify-between gap-x-2 gap-y-1 py-1.5"
            >
                <div
                    class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1"
                >
                    <Identifier
                        label={"task ID " +
                            (start + index + 1) +
                            " (" +
                            label +
                            ")"}
                        value={row.task_id}
                    />
                    {#if repeated}
                        <span>Trial {row.repetition}</span>
                    {/if}
                </div>
                <span>
                    {labelStatus(row.before)} → {labelStatus(row.after)}
                </span>
            </li>
        {/each}
    </ul>
</details>
