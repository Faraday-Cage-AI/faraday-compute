<script lang="ts">
    import { reason, type Counts, type Reason } from "./checks.ts";
    let {
        counts,
        previous,
        reasons,
        onFilter,
        selected = "",
    }: {
        counts: Counts;
        previous?: Counts;
        reasons: Reason[];
        onFilter?: (filter: string) => void;
        selected?: string;
    } = $props();

    const percent = (a: number, b: number) =>
        b ? ((100 * a) / b).toFixed(1).replace(/\.0$/, "") + "%" : "—";
    const reviewed = $derived(
        counts.caught +
            counts.missed +
            counts.false_alarms +
            counts.correct_passes,
    );
    const shift = $derived(
        previous?.checked && counts.checked
            ? 100 *
                  (counts.flagged / counts.checked -
                      previous.flagged / previous.checked)
            : null,
    );
</script>

<div class="grid gap-3">
    <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span class="text-lg font-medium tabular-nums">
            {counts.flagged} flagged
        </span>
        <span class="text-sm">
            {counts.checked} of {counts.requests} checked
        </span>
        {#if counts.requests > counts.checked}
            <span class="text-xs text-muted-foreground">
                {counts.requests - counts.checked} skipped
            </span>
        {/if}
        {#if counts.checked}
            <span class="text-xs text-muted-foreground">
                {percent(counts.flagged, counts.checked)} flagged{#if previous && shift !== null}
                    · {shift > 0 ? "+" : ""}{shift.toFixed(1)} pp vs previous {previous.checked}
                    of {previous.requests} checked
                {/if}
            </span>
        {/if}
    </div>
    {#if counts.checked}
        {#if reasons.length}
            <div class="grid gap-1">
                {#each reasons as item (reason(item))}
                    {@const key = reason(item)}
                    {#snippet bar()}
                        <span class="min-w-0 wrap-anywhere">{key}</span>
                        <span
                            class="h-1.5 overflow-hidden rounded-full bg-muted"
                        >
                            <span
                                class="block h-full rounded-full bg-amber-600"
                                style:width={(100 * item.count) /
                                    counts.flagged +
                                    "%"}
                            ></span>
                        </span>
                        <span class="text-right tabular-nums">
                            {item.count}
                        </span>
                    {/snippet}
                    {#if onFilter}
                        <button
                            type="button"
                            aria-pressed={selected === key}
                            class="grid grid-cols-[minmax(0,1fr)_minmax(3rem,1fr)_2rem] items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-muted aria-pressed:bg-muted"
                            onclick={() =>
                                onFilter?.(selected === key ? "" : key)}
                        >
                            {@render bar()}
                        </button>
                    {:else}
                        <div
                            class="grid grid-cols-[minmax(0,1fr)_minmax(3rem,1fr)_2rem] items-center gap-2 px-2 py-1.5"
                        >
                            {@render bar()}
                        </div>
                    {/if}
                {/each}
            </div>
        {/if}
        {#if reviewed}
            <div class="rounded-md bg-muted/60 px-3 py-2 text-xs leading-5">
                <span class="font-medium">On {reviewed} graded replies</span>
                <span class="ml-1">
                    {`${counts.caught} ${counts.caught === 1 ? "error" : "errors"} caught · ${counts.missed} missed · ${counts.false_alarms} correct ${counts.false_alarms === 1 ? "reply" : "replies"} flagged`}
                </span>
            </div>
        {:else}
            <p class="text-xs text-muted-foreground">
                Review replies to see which errors this check misses.
            </p>
        {/if}
    {:else}
        <p class="text-sm text-muted-foreground">
            No eligible replies in this window. Only completed, unredacted
            outputs with evaluation permission can be checked.
        </p>
    {/if}
</div>
