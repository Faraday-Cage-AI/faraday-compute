<script lang="ts">
    import { SvelteURLSearchParams } from "svelte/reactivity";
    import { Button } from "#lib/components/ui/button/index.js";
    import ArrowDownIcon from "@lucide/svelte/icons/arrow-down";
    import { type Study } from "./efficiency.ts";

    import {
        detail,
        type Row,
        type Ranking,
        type Limits,
        validPoint,
    } from "./comparison.ts";
    import RunChart from "./run-chart.svelte";
    import ChartIcon from "@lucide/svelte/icons/chart-scatter";
    import ListIcon from "@lucide/svelte/icons/list";
    import Sliders from "@lucide/svelte/icons/sliders-horizontal";
    import { useStudio } from "#lib/state/context.ts";
    const studio = useStudio();
    let chart = $state(true);
    let filtering = $state(false);
    interface Report {
        study: string;
        cases: number;
        configurations: number;
        unpriced: number;
        matching: number;
        choices: Row[];
    }
    let {
        study,
        load,
        select,
    }: {
        study: Study;
        load: (url: string) => Promise<Report | null>;
        select: (id: string) => void;
    } = $props();

    let rank = $state<Ranking>("accuracy");
    let minimum = $state<number>();
    let maximum = $state<number>();
    const appliedCount = $derived(
        Number(minimum !== undefined) + Number(maximum !== undefined),
    );
    let snapshot = $state.raw<
        (Report & { scope: string; version: string; filters: Limits }) | null
    >(null);
    const filters = $derived({
        rank_by: rank,
        minimum_accuracy_pct: minimum ?? 0,
        maximum_p95_ms: maximum,
    } satisfies Limits);
    let error = $state(false);
    let retry = $state(0);
    const invalid = $derived(
        (minimum !== undefined && (minimum < 0 || minimum > 100)) ||
            (maximum !== undefined && maximum <= 0),
    );
    const field =
        "block h-9 w-full min-w-0 rounded-md border bg-background px-2 text-sm font-normal tabular-nums";
    const scope = $derived(
        JSON.stringify([
            studio.workspaceId,
            studio.workspace?.tenant,
            study.study,
            study.count,
        ]),
    );
    const version = $derived(
        JSON.stringify([
            scope,
            study.runs.map((r) => [r.id, r.state, r.rows.length]),
        ]),
    );
    function present(choice: Row) {
        return study.runs.some(
            (run) =>
                run.id === choice.run_id &&
                run.state === "completed" &&
                run.model === choice.model,
        );
    }
    // Keep the current pair during filter changes and new arrivals, never across
    // workspaces, studies or removal of a displayed run.
    const report = $derived(
        snapshot?.scope === scope && snapshot.choices.every(present)
            ? snapshot
            : null,
    );
    const updating = $derived(
        report !== null &&
            (report.filters !== filters || report.version !== version),
    );
    $effect(() => {
        const applied = filters;
        const params = new SvelteURLSearchParams({
            rank_by: applied.rank_by,
            minimum_accuracy_pct: String(applied.minimum_accuracy_pct),
        });
        if (applied.maximum_p95_ms !== undefined)
            params.set("maximum_p95_ms", String(applied.maximum_p95_ms));
        const requested = version;
        const reload = retry;
        let live = true;
        error = false;
        if (invalid) return;
        const timer = setTimeout(async () => {
            try {
                const result = await load(
                    "/v1/operator/inference-study/shortlist?" + params,
                );
                if (!live || version !== requested || reload !== retry) return;
                if (
                    !result ||
                    result.study !== study.study ||
                    result.cases !== study.count ||
                    new Set(result.choices.map((r) => r.run_id + "-" + r.path))
                        .size !== result.choices.length ||
                    !result.choices.every(
                        (choice) => validPoint(choice) && present(choice),
                    )
                )
                    throw new Error();
                snapshot = {
                    ...result,
                    scope,
                    version: requested,
                    filters: applied,
                };
            } catch {
                if (live) error = true;
            }
        }, 180);
        return () => {
            live = false;
            clearTimeout(timer);
        };
    });
</script>

<section
    aria-label="Compare completed runs"
    class="@container flex min-w-0 flex-col gap-6 border-b pt-4 pb-6"
>
    <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
            <h2
                class="text-[2.15rem] leading-tight font-semibold tracking-[-.04em]"
            >
                Compare runs
            </h2>
            <p class="mt-1 text-xs text-muted-foreground" role="status">
                {#if updating && !error && !invalid}
                    Updating comparison…
                {:else}
                    {study.count.toLocaleString()} synthetic cases · Best per model
                    and method
                {/if}
            </p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
            <label>
                <span class="sr-only">Rank by</span>
                <select class={field} bind:value={rank}>
                    <option value="accuracy">Highest accuracy</option>
                    <option value="latency">Lowest p95</option>
                    <option value="cost">Lowest cost</option>
                </select>
            </label>
            <Button
                variant="outline"
                aria-expanded={filtering || invalid}
                aria-controls="comparison-limits"
                onclick={() => (filtering = !filtering)}
            >
                <Sliders data-icon="inline-start" />Filters{#if appliedCount}
                    ({appliedCount}){/if}
            </Button>
            {#if report && report.choices.length > 1}
                <div
                    role="group"
                    aria-label="Comparison view"
                    class="flex w-fit items-center gap-1 rounded-lg bg-muted p-1"
                >
                    <Button
                        variant="ghost"
                        size="sm"
                        disabled={updating || invalid || error}
                        class="size-8 rounded-md aria-pressed:bg-background aria-pressed:shadow-xs"
                        title="Chart"
                        aria-pressed={chart}
                        onclick={() => (chart = true)}
                    >
                        <ChartIcon class="size-4" /><span class="sr-only">
                            Chart
                        </span>
                    </Button>
                    <Button
                        variant="ghost"
                        size="sm"
                        disabled={updating || invalid || error}
                        class="size-8 rounded-md aria-pressed:bg-background aria-pressed:shadow-xs"
                        title="Table"
                        aria-pressed={!chart}
                        onclick={() => (chart = false)}
                    >
                        <ListIcon class="size-4" /><span class="sr-only">
                            Table
                        </span>
                    </Button>
                </div>
            {/if}
        </div>
    </div>
    <div id="comparison-limits" hidden={!filtering && !invalid}>
        <div
            class="flex flex-wrap items-end justify-end gap-2 text-xs font-medium [&_label]:max-w-36"
        >
            <label class="grid gap-1">
                Min accuracy %
                <input
                    class={field}
                    type="number"
                    min="0"
                    max="100"
                    step="any"
                    placeholder="Any"
                    bind:value={minimum}
                />
            </label>
            <label class="grid gap-1">
                Max p95 (ms)
                <input
                    class={field}
                    type="number"
                    min="0"
                    step="any"
                    placeholder="Any"
                    bind:value={maximum}
                />
            </label>
            <Button
                size="sm"
                variant="ghost"
                disabled={!appliedCount}
                onclick={() => (minimum = maximum = undefined)}
            >
                Clear
            </Button>
        </div>
    </div>
    {#if invalid}
        <p role="alert" class="text-sm text-destructive">
            Use 0 to 100% accuracy and a positive latency limit.
        </p>
    {:else if error}
        <div class="flex flex-wrap items-center gap-3 text-sm" role="alert">
            Measurements could not be matched to this study.
            <Button variant="outline" size="sm" onclick={() => retry++}>
                Retry comparison
            </Button>
        </div>
    {:else if report}
        <div
            class="grid min-w-0 gap-4 aria-busy:opacity-55 motion-safe:transition-opacity"
            aria-busy={updating}
            inert={updating}
        >
            {#if report.choices.length}
                {#if report.choices.length > 1}
                    <div hidden={!chart}>
                        <RunChart
                            rows={report.choices}
                            {select}
                            study={report.study}
                            criteria={report.filters}
                            workspace={studio.workspaceId}
                            tenant={studio.workspace?.tenant ?? ""}
                        />
                    </div>
                {/if}
                {#if !chart || report.choices.length === 1}
                    <div
                        class="hidden gap-4 border-b pb-2 text-xs font-medium text-muted-foreground lg:grid lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)_7rem_9rem_1.5rem]"
                    >
                        <span>Model and method</span><span>Accuracy</span><span
                            class="text-right"
                        >
                            p95 latency
                        </span><span class="text-right">
                            Warm $ / 1k correct
                        </span>
                    </div>
                    <ul class="-my-2 divide-y">
                        {#each report.choices as row (row.run_id + "-" + row.path)}
                            <li>
                                <button
                                    type="button"
                                    class="group grid w-full min-w-0 grid-cols-2 items-center gap-3 rounded-md py-3 text-left text-sm tabular-nums transition-colors outline-none hover:bg-muted/70 focus-visible:ring-2 focus-visible:ring-ring lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)_7rem_9rem_1.5rem] lg:gap-4"
                                    onclick={() => select(row.run_id)}
                                >
                                    <span
                                        class="col-span-2 flex min-w-0 flex-col gap-1 lg:col-span-1"
                                    >
                                        <span
                                            class="font-semibold wrap-anywhere text-primary"
                                        >
                                            {row.model}
                                            <span
                                                class="ml-1 text-xs font-normal text-muted-foreground"
                                            >
                                                {row.path}
                                            </span>
                                        </span>
                                        <span
                                            class="text-xs wrap-anywhere text-muted-foreground"
                                        >
                                            {detail(row)}
                                        </span>
                                    </span>
                                    <span
                                        class="col-span-2 flex flex-col gap-1 lg:col-span-1"
                                    >
                                        <span
                                            class="flex items-center justify-between gap-2"
                                        >
                                            <strong>
                                                {row.accuracy_pct.toFixed(2)}%
                                            </strong><span
                                                class="text-xs text-muted-foreground"
                                            >
                                                {row.correct.toLocaleString()}/{row.attempts.toLocaleString()}
                                            </span>
                                        </span>
                                        <progress
                                            aria-label={row.model + " accuracy"}
                                            max="100"
                                            value={row.accuracy_pct}
                                            class="h-1 w-full overflow-hidden rounded-full [&::-webkit-progress-bar]:bg-muted [&::-webkit-progress-value]:bg-primary"
                                        ></progress>
                                    </span>
                                    <span class="lg:text-right">
                                        <span
                                            class="block text-xs text-muted-foreground lg:hidden"
                                        >
                                            p95 latency
                                        </span>{row.p95_ms.toLocaleString(
                                            undefined,
                                            {
                                                maximumFractionDigits: 2,
                                            },
                                        )} ms
                                    </span>
                                    <span class="text-right">
                                        <span
                                            class="block text-xs text-muted-foreground lg:hidden"
                                        >
                                            Warm $ / 1k correct
                                        </span>{row.warm_usd_per_1000_correct ===
                                        null
                                            ? "Unavailable"
                                            : "$" +
                                              row.warm_usd_per_1000_correct.toPrecision(
                                                  4,
                                              )}
                                    </span>
                                    <span
                                        class="flex items-center gap-1 text-xs text-primary"
                                    >
                                        <span class="lg:sr-only">
                                            View run
                                        </span><ArrowDownIcon
                                            aria-hidden="true"
                                            class="size-4"
                                        />
                                    </span>
                                </button>
                            </li>
                        {/each}
                    </ul>
                {/if}
            {:else}
                <p role="status" class="rounded-md bg-muted p-3 text-sm">
                    {report.filters.rank_by === "cost" &&
                    report.configurations === report.unpriced
                        ? "No run has a cost per correct answer. Choose accuracy or latency to compare unpriced runs."
                        : "No completed configuration matches these limits."}
                    <Button
                        variant="link"
                        size="sm"
                        onclick={() => {
                            rank = "accuracy";
                            minimum = maximum = undefined;
                        }}
                    >
                        Reset filters
                    </Button>
                </p>
            {/if}
            <p
                class="text-xs leading-relaxed text-muted-foreground"
                role="status"
            >
                {#if report.matching !== report.configurations}
                    {report.matching} of {report.configurations} runs ·
                {/if}
                {#if report.unpriced === report.configurations}
                    <span
                        class:sr-only={report.matching ===
                            report.configurations &&
                            !report.choices.some((row) => row.repeats > 1)}
                    >
                        No hourly rate for these runs
                    </span>
                {:else}
                    Warm cost excludes startup, idle time and training
                    {#if report.unpriced}
                        · {report.unpriced} unpriced
                    {/if}
                {/if}
                {#if report.choices.some((row) => row.repeats > 1)}
                    · Worst p95 across repeats
                {/if}
            </p>
        </div>
    {:else}
        <p role="status" class="text-sm text-muted-foreground">
            Checking completed runs…
        </p>
    {/if}
</section>
