<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import type { LabelRow, Labels } from "./upload-labels.ts";

    let {
        source,
        context,
        choose,
        mapColumns,
        cancel,
    }: {
        source: Labels;
        context: NonNullable<Labels["context"]>;
        choose: (rows: LabelRow[]) => void;
        mapColumns: () => void;
        cancel: () => void;
    } = $props();
    let index = $state(0);
</script>

<section
    class="mx-auto mt-5 max-w-3xl space-y-4 rounded-xl border p-4 text-sm sm:p-6"
    aria-label="Row context"
>
    <div class="flex flex-wrap items-center justify-between gap-3">
        <h3 class="font-semibold">
            {"blocked" in context
                ? "Review the context column"
                : "Include the facts for each request?"}
        </h3>
        <Button size="sm" variant="ghost" onclick={cancel}>Change file</Button>
    </div>
    {#if source.omitted.length}
        <p class="text-xs [overflow-wrap:anywhere] text-muted-foreground">
            Excluded by data checks · Rows {source.omitted.join(", ")}
        </p>
    {/if}
    {#if "blocked" in context}
        <p role="status">
            Context omitted. Check row {context.blocked} for missing text, private
            details, line breaks or length. Each complete prompt can have up to 4,000
            characters.
        </p>
    {:else}
        <p class="text-muted-foreground">
            These facts will go into draft requests and saved examples if you
            add them. Check for answers or private details first.
        </p>
        <div class="space-y-3 rounded-lg border p-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
                <span class="text-xs text-muted-foreground">
                    Row {context.rows[index].row} · {index + 1} of {context.rows
                        .length}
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
                        disabled={index + 1 >= context.rows.length}
                        onclick={() => index++}
                    >
                        Next
                    </Button>
                </div>
            </div>
            <p
                dir="auto"
                class="max-h-56 overflow-y-auto [overflow-wrap:anywhere] whitespace-pre-wrap"
            >
                {context.rows[index].prompt}
            </p>
        </div>
    {/if}
    <div class="flex flex-wrap gap-2">
        {#if "rows" in context}
            <Button
                onclick={() => {
                    if ("rows" in context) choose(context.rows);
                }}
            >
                Add row context
            </Button>
        {/if}
        <Button variant="outline" onclick={() => choose(source.rows)}>
            Use prompts only
        </Button>
        <Button variant="ghost" onclick={mapColumns}>Map columns</Button>
    </div>
</section>
