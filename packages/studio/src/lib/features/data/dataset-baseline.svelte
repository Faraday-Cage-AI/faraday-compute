<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { type Choice, type Summary, pageSize } from "./dataset-baseline.ts";
    import { formatMetric, type CostBasis } from "./dataset-history.ts";

    let {
        summary,
        others,
        offset,
        basis,
        inspect,
        compare,
    }: {
        summary: Summary;
        others: Choice[];
        offset: number;
        basis: CostBasis;
        inspect: (choice: Choice) => void;
        compare: (start: number) => void;
    } = $props();

    const measured = $derived(
        basis === "measured" && summary.warmup_trials_per_model > 0,
    );
    const price = $derived(
        measured ? "measured_usd_per_correct" : "usd_per_correct",
    );
    const end = $derived(offset + summary.rows.length);
</script>

<section
    class="min-w-0 space-y-2"
    aria-label="Changes from baseline"
    aria-live="polite"
>
    <p class="font-medium">
        Changes from baseline · {summary.unique_tasks} tasks{#if summary.trials !== summary.unique_tasks}
            · {summary.trials} trials{/if}
    </p>
    <p class="text-xs text-muted-foreground">
        Accuracy in percentage points. Cost per correct answer uses recorded
        request charges
        {#if summary.warmup_trials_per_model}
            {measured ? "excluding warm-ups" : "including warm-ups"}{/if}. A
        dash means unavailable.
    </p>
    <ul class="divide-y rounded-md border bg-background">
        {#each summary.rows as pair, i (pair.candidate_run_id + ":" + pair.candidate)}
            {@const choice = others[offset + i]}
            {@const matched =
                summary.baseline_requests_per_minute ===
                pair.candidate_requests_per_minute}
            {@const metrics = pair.metrics}
            {@const moreCorrect = pair.counts.fixed > pair.counts.regressed}
            {@const cheaper = Number(metrics[price]?.delta) < 0}
            {@const faster = matched && Number(metrics.p95_ms.delta) < 0}
            <li class="min-w-0 space-y-2 p-3">
                <div class="flex flex-wrap items-center justify-between gap-1">
                    <div class="min-w-0 [overflow-wrap:anywhere]">
                        <strong class="font-medium">{choice.label}</strong>
                        <p class="text-xs text-muted-foreground">
                            {pair.counts.fixed} fixed · {pair.counts.regressed} regressed
                        </p>
                    </div>
                    <Button
                        size="sm"
                        variant="outline"
                        aria-label={"Inspect " + choice.label}
                        onclick={() => inspect(choice)}
                    >
                        Inspect tasks
                    </Button>
                </div>
                <dl class="grid gap-x-2 gap-y-1 text-xs tabular-nums">
                    <div>
                        <dt>Accuracy</dt>
                        <dd class:gain={moreCorrect}>
                            {formatMetric(
                                "pass_rate",
                                metrics.pass_rate.delta,
                                true,
                            )}
                        </dd>
                    </div>
                    <div>
                        <dt>Cost / correct</dt>
                        <dd class:gain={cheaper}>
                            {formatMetric(
                                price,
                                metrics[price]?.delta ?? null,
                                true,
                            )}
                        </dd>
                    </div>
                    <div>
                        <dt>p95 latency</dt>
                        <dd class:gain={faster}>
                            {matched
                                ? formatMetric(
                                      "p95_ms",
                                      metrics.p95_ms.delta,
                                      true,
                                  )
                                : "Different request limits"}
                        </dd>
                    </div>
                </dl>
                {#if moreCorrect && cheaper && faster}
                    <p class="gain text-xs">
                        Improved on all three for these trials.
                    </p>
                {/if}
            </li>
        {/each}
    </ul>
    {#if others.length > pageSize}
        <div class="flex flex-wrap items-center gap-2 text-xs">
            <span class="mr-auto">
                {end === offset + 1 ? end : offset + 1 + "–" + end} of {others.length}
                results
            </span>
            <Button
                size="sm"
                variant="outline"
                disabled={!offset}
                onclick={() => compare(offset - pageSize)}
            >
                Previous
            </Button>
            <Button
                size="sm"
                variant="outline"
                disabled={end === others.length}
                onclick={() => compare(end)}
            >
                Next
            </Button>
        </div>
    {/if}
</section>

<style>
    dt {
        color: var(--muted-foreground);
    }
    dd {
        font-weight: 500;
        overflow-wrap: anywhere;
    }
    .gain {
        color: var(--color-emerald-700);
    }
    :global(.dark) .gain {
        color: var(--color-emerald-400);
    }
    dl {
        grid-template-columns: repeat(3, minmax(0, 1fr));
    }
    @container (max-width: 24rem) {
        dl {
            grid-template-columns: minmax(0, 1fr);
        }
        dl div {
            display: flex;
            justify-content: space-between;
            gap: 0.5rem;
        }
        dd {
            text-align: right;
        }
    }
</style>
