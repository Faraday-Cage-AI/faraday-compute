<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { openDatasetCheckpoints } from "../models/comparison.ts";
    import DatasetChanges from "./dataset-changes.svelte";
    import { onMount } from "svelte";
    import { SvelteMap } from "svelte/reactivity";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { labelStatus, short, timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { measurementCost } from "../environments/comparisons/measurements.ts";
    import { openEnvironmentReport } from "../environments/open.ts";
    import {
        displayRevision,
        groupedScores,
        comparableScores,
        scoreOrders,
        sortedScores,
        type CostBasis,
        type ScoreOrder,
        milliseconds,
        type DatasetPage,
        type DatasetRun,
    } from "./dataset-history.ts";

    let { dataset }: { dataset: string } = $props();
    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const epoch = studio.epoch;
    let alive = true;
    let runs = $state.raw<DatasetRun[]>([]);
    let next = $state<number | null>(null);
    let loading = $state(false);
    let failed = $state(false);
    const groups = $derived(groupedScores(runs));
    let sort = $state<ScoreOrder>("saved");
    const canSplit = $derived(
        runs.some((run) =>
            run.rows.some(
                (row) =>
                    row.warmup_trials > 0 && row.measured_usd !== undefined,
            ),
        ),
    );
    let selectedBasis = $state<CostBasis>("all");
    const basis = $derived(canSplit ? selectedBasis : "all");
    const chargesLabel = $derived(
        basis === "measured" ? "After warm-up" : "Charges",
    );
    const current = () => alive && studio.connected && epoch === studio.epoch;

    async function load(offset = 0) {
        if (loading || !current()) return;
        const id = dataset;
        loading = true;
        failed = false;
        try {
            const page = await studio.api<DatasetPage>(
                "/v1/environments/datasets/" +
                    encodeURIComponent(id) +
                    "/benchmarks?offset=" +
                    offset +
                    "&limit=10",
            );
            if (!current() || id !== dataset) return;
            if (
                page.dataset_id !== id ||
                !Array.isArray(page.items) ||
                page.model_requests_made !== 0
            )
                throw new Error("Unexpected dataset history");
            const entries = new SvelteMap(
                (offset ? runs : []).map((run) => [run.id, run]),
            );
            for (const run of page.items) entries.set(run.id, run);
            runs = Array.from(entries.values());
            next = page.next_offset;
        } catch {
            if (current() && dataset === id) {
                // The source may have been withdrawn since the last page.
                runs = [];
                next = null;
                failed = true;
            }
        } finally {
            if (current()) loading = false;
        }
    }
    onMount(() => {
        void load();
        return () => {
            alive = false;
        };
    });
</script>

{#snippet checkpoints()}
    <Button
        size="sm"
        variant="outline"
        onclick={() => openDatasetCheckpoints(studio, dataset)}
    >
        Compare checkpoints
    </Button>
{/snippet}

{#if studio.connected && studio.epoch === epoch}
    <section
        aria-label="Model results"
        class="flex min-w-0 flex-col gap-3 border-y py-4"
    >
        <div class="flex flex-wrap items-center gap-2">
            <h3 class="mr-auto text-sm font-medium">Model results</h3>
            {#if !failed && !loading && runs.length && /^[a-f0-9]{64}$/.test(dataset)}
                {@render checkpoints()}
            {/if}
            <Button
                size="sm"
                variant="ghost"
                disabled={loading}
                onclick={() => load()}
            >
                {loading ? "Loading…" : failed ? "Retry" : "Refresh results"}
            </Button>
        </div>
        {#if failed}
            <p role="alert" class="text-sm text-destructive">
                Couldn’t load the latest results.
            </p>
        {:else if !loading && !runs.length}
            <div class="flex flex-wrap items-center justify-between gap-3">
                <div class="text-sm text-muted-foreground">
                    <p>No benchmark runs saved for this dataset version.</p>
                    {#if /^[a-f0-9]{64}$/.test(dataset)}
                        <p class="text-foreground">
                            Checkpoints show training scores and rechecks.
                        </p>
                    {/if}
                </div>
                {#if /^[a-f0-9]{64}$/.test(dataset)}
                    {@render checkpoints()}
                {/if}
            </div>
        {/if}
        {#if groups.some(comparableScores) || canSplit}
            <div class="flex flex-wrap gap-x-5 gap-y-2">
                {#if canSplit}
                    <label
                        class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground"
                    >
                        Request costs
                        <NativeSelect.Root
                            size="sm"
                            class="max-w-full"
                            aria-label="Request costs"
                            bind:value={selectedBasis}
                        >
                            <NativeSelect.Option value="all">
                                Include warm-ups
                            </NativeSelect.Option>
                            <NativeSelect.Option value="measured">
                                After warm-up
                            </NativeSelect.Option>
                        </NativeSelect.Root>
                    </label>
                {/if}
                {#if groups.some(comparableScores)}
                    <label
                        class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground"
                    >
                        Sort each test set
                        <NativeSelect.Root
                            size="sm"
                            class="max-w-full"
                            aria-label="Sort saved scores"
                            bind:value={sort}
                        >
                            {#each Object.entries(scoreOrders) as [key, label] (key)}
                                <NativeSelect.Option value={key}>
                                    {label}
                                </NativeSelect.Option>
                            {/each}
                        </NativeSelect.Root>
                    </label>
                {/if}
            </div>
        {/if}
        {#each groups as group (group[0].comparison_group ?? group[0].id)}
            {@const first = group[0]}
            <div class="flex min-w-0 flex-col gap-2">
                <h4 class="text-sm font-medium">
                    {first.split === "test" ? "Held-out" : "Development"} · {first.unique_tasks ??
                        "?"} of {first.split_size} tasks
                    {#if first.repetitions > 1}
                        · {first.repetitions} trials each{/if}
                    {#if first.original_prompt_only}
                        · Original prompt only{/if}
                </h4>
                <p class="text-xs text-muted-foreground">
                    {labelStatus(first.metric)} · {first.comparison_group
                        ? "Set " + short(first.comparison_group)
                        : "Unverified task set"} · Grader {short(
                        first.grader,
                    ) || "unknown"}
                </p>
                <Table.Root aria-label="Saved scores" data-stacked>
                    <Table.Header>
                        <Table.Row>
                            <Table.Head>Model / report</Table.Head>
                            <Table.Head>Passed</Table.Head>
                            <Table.Head>p50 / p95</Table.Head>
                            <Table.Head>Tokens</Table.Head>
                            <Table.Head>{chargesLabel}</Table.Head>
                            <Table.Head>Per correct</Table.Head>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {#each sortedScores(group, sort, basis) as { run, row, costs } (run.id + ":" + row.endpoint)}
                            {@const endpoint = modelLabel(row.endpoint)}
                            {@const name = row.model
                                ? modelLabel(row.model)
                                : endpoint}
                            <Table.Row>
                                <Table.Cell data-wide>
                                    <button
                                        class="text-left font-medium break-all whitespace-normal text-primary hover:underline"
                                        onclick={() =>
                                            openEnvironmentReport(
                                                studio,
                                                run.id,
                                            )}
                                    >
                                        {name}
                                    </button>
                                    <small
                                        class="block text-xs break-all whitespace-normal text-muted-foreground"
                                    >
                                        {#if name !== endpoint}{endpoint} ·
                                        {/if}
                                        {#if row.revision}
                                            <span title={row.revision}>
                                                {displayRevision(row.revision)}
                                            </span>
                                        {:else}
                                            Revision unknown
                                        {/if}
                                    </small>
                                    <small
                                        class="block text-xs text-muted-foreground"
                                    >
                                        {timestamp(run.created_at)}
                                    </small>
                                </Table.Cell>
                                <Table.Cell
                                    data-label="Passed"
                                    class="tabular-nums"
                                >
                                    {row.passed}/{row.planned_cases}
                                    {#if row.complete && row.pass_rate !== null}
                                        <strong class="block">
                                            {(100 * row.pass_rate).toFixed(1)}%
                                        </strong>
                                        {#if row.passed < row.planned_cases}
                                            <button
                                                class="text-xs text-primary hover:underline"
                                                onclick={() =>
                                                    openEnvironmentReport(
                                                        studio,
                                                        run.id,
                                                        row.endpoint,
                                                    )}
                                            >
                                                {row.planned_cases - row.passed} missed
                                            </button>
                                        {/if}
                                    {:else}
                                        <small
                                            class="block text-xs text-muted-foreground"
                                        >
                                            Incomplete · {row.completed_cases}
                                            finished
                                        </small>
                                        <small
                                            class="block text-xs text-muted-foreground"
                                        >
                                            {labelStatus(
                                                run.status,
                                            )}{row.request_failures
                                                ? " · " +
                                                  row.request_failures +
                                                  " request failures"
                                                : ""}
                                        </small>
                                    {/if}
                                </Table.Cell>
                                <Table.Cell data-label="p50 / p95">
                                    {milliseconds(row.p50_ms)}<span
                                        class="block text-muted-foreground"
                                    >
                                        {milliseconds(row.p95_ms)}
                                    </span>
                                    {#if row.requests_per_minute}
                                        <small
                                            class="block text-xs text-muted-foreground"
                                        >
                                            Limit {row.requests_per_minute} requests/min
                                        </small>
                                    {/if}
                                </Table.Cell>
                                <Table.Cell data-label="Tokens">
                                    {row.tokens?.toLocaleString() ?? "Unknown"}
                                </Table.Cell>
                                <Table.Cell data-label={chargesLabel}>
                                    {costs.recorded_usd == null
                                        ? "Unconfirmed"
                                        : measurementCost(costs.recorded_usd)}
                                    {#if basis === "measured" && row.warmup_trials}
                                        <small
                                            class="block text-xs text-muted-foreground"
                                        >
                                            Total {measurementCost(
                                                row.recorded_usd,
                                            )}
                                        </small>
                                    {:else if row.recorded_usd == null && row.estimated_tokens_usd != null}
                                        <small
                                            class="block text-xs text-muted-foreground"
                                        >
                                            {measurementCost(
                                                row.estimated_tokens_usd,
                                            )} est.
                                        </small>
                                    {/if}
                                </Table.Cell>
                                <Table.Cell data-label="Per correct">
                                    {row.complete && !row.passed
                                        ? "No passes"
                                        : measurementCost(
                                              costs.usd_per_correct,
                                          )}
                                    {#if basis === "measured" && row.warmup_trials && row.passed}
                                        <small
                                            class="block text-xs text-muted-foreground"
                                        >
                                            With warm-up {measurementCost(
                                                row.usd_per_correct,
                                            )}
                                        </small>
                                    {/if}
                                </Table.Cell>
                            </Table.Row>
                        {/each}
                    </Table.Body>
                </Table.Root>
                {#key group}
                    <DatasetChanges {dataset} runs={group} />
                {/key}
            </div>
        {/each}
        {#if runs.length}
            <p class="text-xs text-muted-foreground">
                Latency is per task. Charges exclude infrastructure. Estimates
                use token rates.
                {#if basis === "measured"}
                    Charges and cost per correct exclude warm-up requests.
                    Tokens and totals still include them.
                {:else if runs.some( (r) => r.rows.some((row) => row.warmup_trials) )}
                    Tokens and charges include warm-ups.
                {/if}
                {#if runs.some( (r) => r.rows.some((row) => row.requests_per_minute) )}
                    Latency includes waits for request limits.
                {/if}
            </p>
        {/if}
        {#if next !== null}
            <Button
                size="sm"
                variant="outline"
                disabled={loading}
                onclick={() => load(next ?? 0)}
            >
                Show older results
            </Button>
        {/if}
    </section>
{/if}
