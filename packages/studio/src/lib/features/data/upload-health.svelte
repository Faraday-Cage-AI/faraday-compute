<script lang="ts">
    import { profileRows } from "./preparation.ts";
    import type { Example } from "./upload.ts";
    let {
        rows,
        total,
        method,
        extras,
        withheld,
        incomplete,
        feedback,
    }: {
        rows: Example[];
        total: number;
        method: string;
        extras: string[];
        withheld: string[];
        incomplete: string[];
        feedback: boolean;
    } = $props();
    const profile = $derived(profileRows(rows, total));
</script>

<section
    aria-label="Data checks"
    class="mb-3 space-y-1 rounded-lg border bg-muted/25 p-3 text-sm"
>
    <div class="flex flex-wrap justify-between gap-2">
        <strong class="font-medium">
            {profile.percent}% usable · {profile.answers} distinct {profile.answers ===
            1
                ? "answer"
                : "answers"}
        </strong>
        <span>{method}</span>
    </div>
    {#if extras.length}
        <p class="text-xs wrap-anywhere">
            Included with each request · {extras.join(", ")}
        </p>
    {/if}
    {#if withheld.length}
        <p class="text-xs">
            Left out fields that repeat a label · {withheld.join(", ")}
        </p>
    {/if}
    {#if incomplete.length}
        <p class="text-xs">
            Check these fields before including them · {incomplete.join(", ")}
        </p>
    {/if}
    {#if feedback}<p class="text-xs">
            Using corrected answers. Verify each correction before saving.
        </p>{/if}
    {#if profile.copied}
        <p class="text-destructive">
            The input repeats the answer in {profile.copied}
            {profile.copied === 1 ? "row" : "rows"}. Check for leaked answers.
        </p>
    {/if}
    {#if profile.answers === 1}
        <p>
            Every answer is the same. Add different outcomes before measuring
            accuracy.
        </p>
    {:else if profile.imbalanced}
        <p>
            One answer covers {profile.largest} of {rows.length} rows. Check rare
            outcomes separately.
        </p>
    {/if}
</section>
