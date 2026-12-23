<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { criteria, type ReviewResult } from "./reply-review.ts";

    let {
        summary,
        total,
    }: { summary: NonNullable<ReviewResult["summary"]>; total: number } =
        $props();
    const studio = useStudio();
    const label = $derived(modelLabels(studio));

    const usd = (n: number | null) =>
        n === null
            ? "—"
            : n === 0
              ? "$0"
              : n < 0.00000001
                ? "<$0.00000001"
                : "$" + n.toLocaleString("en-US", { maximumFractionDigits: 8 });
    const time = (n: number | null) =>
        n === null
            ? "—"
            : n.toLocaleString(undefined, { maximumFractionDigits: 1 }) + " ms";
</script>

<div class="grid gap-3 sm:grid-cols-2">
    {#each summary.models as row (row.model)}
        <section class="min-w-0 space-y-3 rounded-lg border p-4">
            <h4 class="font-medium [overflow-wrap:anywhere]">
                {label(row.model)}
            </h4>
            <div>
                <strong class="text-2xl font-semibold tabular-nums">
                    {row.accepted} / {total}
                </strong>
                accepted
                <div class="mt-2 h-1.5 overflow-hidden rounded-full bg-muted">
                    <div
                        class="h-full bg-primary"
                        style:width={(100 * row.accepted) / total + "%"}
                    ></div>
                </div>
            </div>
            <dl
                class="grid grid-cols-[1fr_auto] items-baseline gap-x-2 gap-y-1 text-xs tabular-nums"
            >
                <dt class="text-muted-foreground">Preferred</dt>
                <dd class="text-right">{row.wins}</dd>
                {#each criteria as check (check.id)}
                    {@const score = row.criteria?.[check.id]}
                    {#if score}
                        <dt>{check.label}</dt>
                        <dd class="text-right font-medium">
                            {score.met} / {score.rated}
                        </dd>
                    {/if}
                {/each}
                <dt class="text-muted-foreground">Recorded charges</dt>
                <dd class="text-right">{usd(row.recorded_usd)}</dd>
                <dt class="text-muted-foreground">Cost per accepted reply</dt>
                <dd class="text-right">{usd(row.usd_per_accepted)}</dd>
                <dt class="text-muted-foreground">Median time</dt>
                <dd class="text-right">{time(row.p50_ms)}</dd>
                <dt class="text-muted-foreground">P95 time</dt>
                <dd class="text-right">{time(row.p95_ms)}</dd>
            </dl>
        </section>
    {/each}
</div>
<div class="space-y-1">
    <p>
        Both work · {summary.ties}
        <span class="mx-2 text-muted-foreground">/</span>
        Neither works · {summary.neither}
    </p>
    {#if summary.models.some((row) => row.criteria)}
        <p class="text-xs text-muted-foreground">
            Checklist scores count only the pairs you rated for each
            requirement. Your overall choice determines acceptance.
        </p>
    {/if}
    {#if summary.agreement.comparisons}
        <p>
            Reviewer agreement · {summary.agreement.matches} of {summary
                .agreement.comparisons} overlapping votes matched yours.
        </p>
    {:else}
        <p class="text-xs text-muted-foreground">
            No other reviewer has voted on these pairs yet.
        </p>
    {/if}
</div>
{#if summary.revisions.length}
    <details>
        <summary class="cursor-pointer font-medium">
            Your suggested replies · {summary.revisions.length}
        </summary>
        {#each summary.revisions as edit (edit.task_id + ":" + edit.repetition)}
            <div class="mt-2 rounded-lg border p-3">
                <p
                    class="mb-1 text-xs [overflow-wrap:anywhere] text-muted-foreground"
                >
                    {edit.request}{edit.request.length === 240 ? "…" : ""} · Trial
                    {edit.repetition}
                </p>
                <p
                    dir="auto"
                    class="[overflow-wrap:anywhere] whitespace-pre-wrap"
                >
                    {edit.revision}
                </p>
            </div>
        {/each}
    </details>
{/if}
<div class="space-y-1 text-xs text-muted-foreground">
    <p>
        Each model gets credit when both replies work. Cost includes all
        reviewed attempts for that model. A dash means missing data or no
        accepted replies.
    </p>
    <p>
        Development results only. Votes leave the original scores and training
        data unchanged.
    </p>
</div>
