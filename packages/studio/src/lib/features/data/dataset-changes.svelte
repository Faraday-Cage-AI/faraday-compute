<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onDestroy } from "svelte";
    import { SvelteURLSearchParams } from "svelte/reactivity";
    import ArrowLeftRight from "@lucide/svelte/icons/arrow-left-right";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import { short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import DatasetTaskList from "./dataset-task-list.svelte";
    import DatasetMetrics from "./dataset-metrics.svelte";
    import DatasetBaseline from "./dataset-baseline.svelte";
    import {
        pageSize,
        matchesSummary,
        type Summary,
    } from "./dataset-baseline.ts";
    import {
        displayRevision,
        validMetrics,
        type CostBasis,
        type DatasetRun,
        type MatchedMetrics,
    } from "./dataset-history.ts";

    let {
        dataset,
        runs,
        basis,
    }: { dataset: string; runs: DatasetRun[]; basis: CostBasis } = $props();
    const studio = useStudio();
    const epoch = studio.epoch;
    // Keep the endpoint as the exact comparison key even when display names load later.
    const modelLabel = $derived(modelLabels(studio));
    const choices = $derived(
        runs.flatMap((run) =>
            !run.comparison_group || run.original_prompt_only
                ? []
                : run.rows
                      .filter((row) => row.complete && row.pass_rate !== null)
                      .map((row) => ({
                          run: run.id,
                          endpoint: row.endpoint,
                          row,
                          label: [
                              modelLabel(row.model || row.endpoint),
                              row.revision && displayRevision(row.revision),
                              row.model && row.endpoint !== row.model
                                  ? modelLabel(row.endpoint)
                                  : "",
                              short(run.id),
                          ]
                              .filter(Boolean)
                              .join(" · "),
                      })),
        ),
    );
    const labels = {
        regressed: "Regressed",
        fixed: "Fixed",
        both_missed: "Both missed",
        both_passed: "Both passed",
    };
    type Category = keyof typeof labels;
    type Evidence = {
        dataset_id: string;
        comparison_group: string;
        run_id: string;
        candidate_run_id: string;
        baseline: string;
        candidate: string;
        unique_tasks: number;
        trials: number;
        counts: Record<Category, number>;
        items: {
            task_id: string;
            repetition: number;
            category: Category;
            before: string;
            after: string;
        }[];
        model_requests_made: number;
        cost_scope?: string;
        warmup_trials_per_model?: number;
        baseline_requests_per_minute?: number | null;
        candidate_requests_per_minute?: number | null;
        metrics?: MatchedMetrics;
    };
    let before = $state(0);
    let after = $state(1);
    let result = $state.raw<Evidence | null>(null);
    let summary = $state.raw<Summary | null>(null);
    let offset = $state(0);
    const others = $derived(choices.filter((_, index) => index !== before));
    let error = $state(false);
    let loading = $state(false);
    let version = 0;
    function reset() {
        version++;
        result = null;
        summary = null;
        loading = error = false;
    }
    onDestroy(() => {
        version++;
    });
    function changeSelection() {
        offset = 0;
        reset();
    }
    function swap() {
        [before, after] = [after, before];
        changeSelection();
    }
    function inspect(choice: (typeof choices)[number]) {
        after = choices.indexOf(choice);
        void compare();
    }
    async function compare(start?: number) {
        if (
            loading ||
            (start === undefined && before === after) ||
            !studio.connected ||
            studio.epoch !== epoch
        )
            return;
        reset();
        const seq = version;
        const left = choices[before],
            right = choices[after];
        const query = {
            run_id: left.run,
            baseline: left.endpoint,
            candidate_run_id: right.run,
            candidate: right.endpoint,
        };
        const current = () =>
            version === seq && studio.connected && studio.epoch === epoch;
        loading = true;
        try {
            const path =
                "/v1/environments/datasets/" +
                encodeURIComponent(dataset) +
                "/benchmarks/";
            if (start !== undefined) {
                const page = others.slice(start, start + pageSize);
                const params = new SvelteURLSearchParams({
                    run_id: left.run,
                    baseline: left.endpoint,
                });
                for (const choice of page) {
                    params.append("candidate_run_id", choice.run);
                    params.append("candidate", choice.endpoint);
                }
                const data = await studio.api<Summary>(
                    path + "baseline?" + params,
                );
                if (!current()) return;
                if (
                    !matchesSummary(
                        data,
                        dataset,
                        runs[0].comparison_group,
                        left,
                        page,
                    )
                )
                    throw new Error();
                offset = start;
                summary = data;
                return;
            }
            const response = await studio.api<Evidence>(
                path + "changes?" + new URLSearchParams(query),
            );
            if (!current()) return;
            if (
                response.dataset_id !== dataset ||
                response.comparison_group !== runs[0].comparison_group ||
                response.model_requests_made !== 0 ||
                response.run_id !== query.run_id ||
                response.candidate_run_id !== query.candidate_run_id ||
                response.baseline !== query.baseline ||
                response.candidate !== query.candidate ||
                (response.metrics !== undefined &&
                    (response.cost_scope !== "recorded_model_charges" ||
                        (response.metrics?.measured_usd !== undefined &&
                            (!Number.isSafeInteger(left.row.warmup_trials) ||
                                left.row.warmup_trials <= 0 ||
                                left.row.warmup_trials !==
                                    right.row.warmup_trials ||
                                left.row.warmup_trials !==
                                    response.warmup_trials_per_model)) ||
                        !validMetrics(
                            response.metrics,
                            response.counts,
                            response.trials,
                        )))
            )
                throw new Error();
            result = response;
        } catch {
            if (current()) error = true;
        } finally {
            if (current()) loading = false;
        }
    }
</script>

{#if choices.length >= 2 && studio.connected && studio.epoch === epoch}
    <details class="rounded-lg border bg-muted/20 text-sm">
        <summary class="cursor-pointer px-3 py-2 font-medium">
            Compare task outcomes
        </summary>
        <div class="compare flex flex-col gap-3 px-3 pb-3">
            <div
                class="selectors grid min-w-0 grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-end gap-1"
            >
                <div class="min-w-0">
                    <span class="text-xs text-muted-foreground">Baseline</span>
                    <NativeSelect.Root
                        class="w-full min-w-0"
                        aria-label="Baseline result"
                        title={choices[before]?.label}
                        bind:value={before}
                        onchange={changeSelection}
                    >
                        {#each choices as choice, i (i)}
                            <NativeSelect.Option value={i}>
                                {choice.label}
                            </NativeSelect.Option>
                        {/each}
                    </NativeSelect.Root>
                </div>
                <Button
                    size="icon"
                    variant="ghost"
                    aria-label="Swap models"
                    onclick={swap}
                >
                    <ArrowLeftRight />
                </Button>
                <div class="min-w-0">
                    <span class="text-xs text-muted-foreground">Candidate</span>
                    <NativeSelect.Root
                        class="w-full min-w-0"
                        aria-label="Candidate result"
                        title={choices[after]?.label}
                        bind:value={after}
                        onchange={changeSelection}
                    >
                        {#each choices as choice, i (i)}
                            <NativeSelect.Option value={i}>
                                {choice.label}
                            </NativeSelect.Option>
                        {/each}
                    </NativeSelect.Root>
                </div>
            </div>
            <div
                class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground"
            >
                <Button
                    size="sm"
                    variant="outline"
                    disabled={loading || before === after}
                    onclick={() => compare()}
                >
                    {loading ? "Comparing…" : "Show changes"}
                </Button>
                {#if choices.length > 2}
                    <Button
                        size="sm"
                        variant="outline"
                        disabled={loading}
                        onclick={() => compare(offset)}
                    >
                        {offset > 0 && !summary
                            ? "Back to comparison"
                            : others.length <= pageSize
                              ? "Compare all to baseline"
                              : "Compare to baseline"}
                    </Button>
                {/if}
                {before === after
                    ? "Pick two different results."
                    : "Saved results only. No model calls."}
            </div>
            {#if error}
                <p role="alert">
                    Couldn’t match the saved tasks. Refresh results and choose
                    complete scores.
                </p>
            {:else if summary}
                <DatasetBaseline
                    {summary}
                    {others}
                    {offset}
                    {basis}
                    {inspect}
                    {compare}
                />
            {:else if result}
                <section
                    aria-label="Task changes"
                    aria-live="polite"
                    class="flex flex-col gap-2"
                >
                    <p class="font-medium">
                        {result.counts.fixed} fixed · {result.counts.regressed} regressed
                        · {result.counts.both_missed} missed by both
                    </p>
                    <p class="text-xs text-muted-foreground">
                        {result.counts.both_passed} passed by both · {result.unique_tasks}
                        tasks{#if result.trials !== result.unique_tasks}
                            · {result.trials} trials including repeats{/if}
                    </p>
                    {#if result.metrics}
                        <DatasetMetrics
                            metrics={result.metrics}
                            warmups={result.warmup_trials_per_model ?? 0}
                            baselineLimit={result.baseline_requests_per_minute}
                            candidateLimit={result.candidate_requests_per_minute}
                        />
                    {/if}
                    {#each ["regressed", "fixed", "both_missed"] as category (category)}
                        {@const rows = result.items.filter(
                            (t) => t.category === category,
                        )}
                        {#if rows.length}
                            <DatasetTaskList
                                label={labels[category as Category]}
                                {rows}
                                repeated={result.trials !== result.unique_tasks}
                            />
                        {/if}
                    {/each}
                </section>
            {/if}
        </div>
    </details>
{/if}

<style>
    .compare {
        container-type: inline-size;
    }
    @container (max-width: 29rem) {
        .selectors {
            grid-template-columns: minmax(0, 1fr) auto;
        }
        .selectors > :global(button) {
            grid-column: 2;
            grid-row: 1 / span 2;
            align-self: center;
        }
        .selectors :global(select) {
            text-overflow: ellipsis;
        }
        .selectors :global(button svg) {
            transform: rotate(90deg);
        }
    }
</style>
