<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onDestroy } from "svelte";
    import ArrowLeftRight from "@lucide/svelte/icons/arrow-left-right";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import { labelStatus, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { DatasetRun } from "./dataset-history.ts";

    let { dataset, runs }: { dataset: string; runs: DatasetRun[] } = $props();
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
                          label: [
                              modelLabel(row.model || row.endpoint),
                              row.revision &&
                              /^[a-f0-9]{32,64}$/i.test(row.revision)
                                  ? short(row.revision)
                                  : row.revision,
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
    };
    let before = $state(0);
    let after = $state(1);
    let result = $state.raw<Evidence | null>(null);
    let error = $state(false);
    let loading = $state(false);
    let version = 0;
    function reset() {
        version++;
        result = null;
        loading = error = false;
    }
    onDestroy(() => {
        version++;
    });
    function swap() {
        [before, after] = [after, before];
        reset();
    }
    async function compare() {
        if (
            loading ||
            before === after ||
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
            const response = await studio.api<Evidence>(
                "/v1/environments/datasets/" +
                    encodeURIComponent(dataset) +
                    "/benchmarks/changes?" +
                    new URLSearchParams(query),
            );
            if (!current()) return;
            if (
                response.dataset_id !== dataset ||
                response.comparison_group !== runs[0].comparison_group ||
                response.model_requests_made !== 0 ||
                response.run_id !== query.run_id ||
                response.candidate_run_id !== query.candidate_run_id ||
                response.baseline !== query.baseline ||
                response.candidate !== query.candidate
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
        <div class="flex flex-col gap-3 px-3 pb-3">
            <div
                class="grid min-w-0 grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-end gap-1"
            >
                <div class="min-w-0">
                    <span class="text-xs text-muted-foreground">Baseline</span>
                    <NativeSelect.Root
                        class="w-full min-w-0"
                        aria-label="Baseline result"
                        bind:value={before}
                        onchange={reset}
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
                        bind:value={after}
                        onchange={reset}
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
                    onclick={compare}
                >
                    {loading ? "Comparing…" : "Show changes"}
                </Button>
                {before === after
                    ? "Pick two different results."
                    : "Saved results only. No model calls."}
            </div>
            {#if error}
                <p role="alert">
                    Couldn’t match the saved tasks. Refresh results and choose
                    two complete scores.
                </p>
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
                    {#each ["regressed", "fixed", "both_missed"] as category (category)}
                        {@const rows = result.items.filter(
                            (t) => t.category === category,
                        )}
                        {#if rows.length}
                            <details
                                class="rounded-md border bg-background px-2"
                            >
                                <summary class="cursor-pointer py-1.5">
                                    {labels[category as Category]} ({rows.length})
                                </summary>
                                <ul
                                    class="max-h-44 divide-y overflow-auto pb-1 text-xs"
                                >
                                    {#each rows as row (row.task_id + ":" + row.repetition)}
                                        <li
                                            class="flex flex-wrap justify-between gap-1 py-1.5"
                                        >
                                            <span
                                                class="font-mono"
                                                title={row.task_id}
                                            >
                                                {short(
                                                    row.task_id,
                                                )}{#if result.trials !== result.unique_tasks}
                                                    · Trial {row.repetition}{/if}
                                            </span>
                                            <span>
                                                {labelStatus(row.before)} → {labelStatus(
                                                    row.after,
                                                )}
                                            </span>
                                        </li>
                                    {/each}
                                </ul>
                            </details>
                        {/if}
                    {/each}
                </section>
            {/if}
        </div>
    </details>
{/if}
