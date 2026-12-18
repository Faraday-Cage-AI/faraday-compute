<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onMount, untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { NativeSelect } from "#lib/components/ui/native-select/index.js";
    import { short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openWorkflowCosts } from "../open.ts";
    import { measurementCost } from "./measurements.ts";
    import { pairedUnavailable, pairedResultValue } from "./paired.ts";
    import {
        defaultPrice,
        priceChange,
        priceKeys,
        priceLabels,
        readTaskEconomics,
        type PriceKey,
        type TaskEconomics,
    } from "./task-economics.ts";

    let {
        id,
        models,
        target,
        current,
    }: {
        id: string;
        models: string[];
        target?: number;
        current: () => boolean;
    } = $props();
    const uid = $props.id();
    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    let data = $state.raw<TaskEconomics | null>(null);
    let error = $state("");
    let loading = $state(true);
    let baseline = $state(untrack(() => models[0]));
    let deadline = $state<number | undefined>(untrack(() => target ?? 2000));
    let basis = $state<PriceKey>("recorded");
    const edited = $derived(
        data?.state === "analysed" &&
            (data.baseline !== baseline || data.deadline_ms !== deadline),
    );
    let version = 0;

    async function refresh(event?: SubmitEvent) {
        event?.preventDefault();
        if (
            !deadline ||
            !Number.isInteger(deadline) ||
            deadline < 1 ||
            deadline > 600000
        )
            return;
        const ticket = ++version;
        loading = true;
        error = "";
        try {
            const result = await readTaskEconomics(
                studio,
                id,
                models,
                baseline,
                deadline,
            );
            if (!current() || ticket !== version) return;
            if (data?.state !== "analysed" && result.state === "analysed")
                basis = defaultPrice(result);
            data = result;
        } catch {
            if (!current() || ticket !== version) return;
            data = null;
            error = "Couldn’t read the saved cost comparison.";
        } finally {
            if (current() && ticket === version) loading = false;
        }
    }
    onMount(() => {
        void refresh();
        return () => {
            version++;
        };
    });
</script>

<section
    aria-label="Cost per correct, on-time result"
    class="rounded-xl border bg-card text-sm"
>
    <div class="flex flex-wrap items-center justify-between gap-2 px-4 pt-4">
        <h3 class="font-semibold">Cost per correct, on-time result</h3>
        {#if data?.state === "analysed" && !loading && !edited}
            <Button
                variant="link"
                class="h-auto p-0 text-xs"
                onclick={() => {
                    if (current())
                        studio.saveJson(data, `task-economics-${id}.json`);
                }}
            >
                Export results
            </Button>
        {/if}
    </div>
    <form
        aria-label="Task cost settings"
        class="flex flex-wrap items-end gap-2 p-4"
        onsubmit={refresh}
    >
        <div class="min-w-0 grow space-y-1">
            <label
                class="block text-xs text-muted-foreground"
                for={uid + "-model"}
            >
                Current model
            </label>
            <NativeSelect
                class="max-w-full"
                id={uid + "-model"}
                bind:value={baseline}
                disabled={loading}
            >
                {#each models as name (name)}<option value={name}>
                        {modelLabel(name)}
                    </option>{/each}
            </NativeSelect>
        </div>
        <div class="space-y-1">
            <label
                class="block text-xs text-muted-foreground"
                for={uid + "-limit"}
            >
                Time per task (ms)
            </label>
            <Input
                class="w-28"
                id={uid + "-limit"}
                type="number"
                min={1}
                max={600000}
                step={1}
                required
                bind:value={deadline}
                disabled={loading}
            />
        </div>
        <div class="space-y-1">
            <label
                class="block text-xs text-muted-foreground"
                for={uid + "-price"}
            >
                Cost basis
            </label>
            <NativeSelect
                id={uid + "-price"}
                bind:value={basis}
                disabled={loading}
            >
                {#each priceKeys as k (k)}<option value={k}>
                        {priceLabels[k]}
                    </option>{/each}
            </NativeSelect>
        </div>
        <Button
            type="submit"
            size="sm"
            variant={edited ? "default" : "outline"}
            disabled={loading}
        >
            {error ? "Retry" : "Recalculate"}
        </Button>
    </form>
    {#if loading || error || edited}
        <p role="status" class="px-4 pb-4 text-xs text-muted-foreground">
            {loading
                ? "Checking saved results…"
                : error || "Recalculate from this run. No new model requests."}
        </p>
    {:else if data?.state === "unavailable"}
        <p class="px-4 pb-4 text-xs text-muted-foreground">
            {data.reason === "missing_timings"
                ? "Some trials are missing timing data."
                : data.reason === "incomplete_accounting"
                  ? "Some requests could not be matched to a task."
                  : pairedUnavailable({ reason: data.reason })}
        </p>
    {:else if data}
        {@const d = data}
        <p class="px-4 pb-3 text-xs text-muted-foreground" role="status">
            {d.trials_per_model} trials per model · {d.groups} independent groups
            · {d.matches_plan
                ? "Planned target"
                : d.planned_deadline_ms
                  ? `Exploring a different limit. Planned ${d.planned_deadline_ms.toLocaleString()} ms`
                  : "Exploratory time limit"}
        </p>
        {#each d.rows as row (row.model)}
            {@const price = row.prices[basis]}
            <div class="space-y-2 border-t px-4 py-3 tabular-nums">
                <div
                    class="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1"
                >
                    <div class="min-w-0 font-medium break-all">
                        {modelLabel(row.model)}
                        {#if row.model === d.baseline}<span
                                class="ml-1 text-xs font-normal text-muted-foreground"
                            >
                                Current
                            </span>{/if}
                    </div>
                    <div class="flex flex-wrap items-baseline gap-2">
                        <span class="text-xs text-muted-foreground">
                            {priceChange(price.savings_pct)}
                        </span>
                        <strong class="text-base font-semibold">
                            {!row.correct_on_time
                                ? "No on-time passes"
                                : price.usd_per_success == null
                                  ? "Cost unknown"
                                  : measurementCost(price.usd_per_success)}
                        </strong>
                    </div>
                </div>
                <div
                    aria-hidden="true"
                    class="flex h-1.5 w-full overflow-hidden rounded-full bg-muted"
                >
                    <div
                        class="bg-primary"
                        style:width={(100 * row.correct_on_time) /
                            d.trials_per_model +
                            "%"}
                    ></div>
                    <div
                        class="bg-amber-500"
                        style:width={(100 * row.correct_late) /
                            d.trials_per_model +
                            "%"}
                    ></div>
                </div>
                <div
                    class="flex flex-wrap items-baseline justify-between gap-x-2 text-xs text-muted-foreground"
                >
                    <span>
                        <strong class="font-medium text-foreground">
                            {row.correct_on_time} / {d.trials_per_model} correct on
                            time
                        </strong>
                        · {row.correct_late} correct late · {row.missed} failed
                    </span>
                    <span>
                        p95 {pairedResultValue("rollout_p95_ms", row.p95_ms)}
                    </span>
                </div>
                {#if row.lost}
                    <details class="text-xs">
                        <summary
                            class="cursor-pointer text-amber-800 dark:text-amber-300"
                        >
                            {row.lost} previously on-time {row.lost === 1
                                ? "pass"
                                : "passes"} lost · {row.gained} gained
                        </summary>
                        {#each row.regressions as missed (missed.task_id + ":" + missed.repetition)}
                            <p class="pt-1 text-muted-foreground">
                                {`${short(missed.task_id)} · Round ${missed.repetition} · ${missed.reason.replaceAll("_", " ")}`}
                            </p>
                        {/each}
                    </details>
                {:else if row.gained}
                    <p class="text-xs">
                        {row.gained} additional on-time {row.gained === 1
                            ? "pass"
                            : "passes"}. All prior on-time passes kept.
                    </p>
                {/if}
                {#if basis === "plan" && row.cheaper_from_monthly_attempts}
                    <p class="text-xs">
                        Lower projected cost per success from {row.cheaper_from_monthly_attempts.toLocaleString()}
                        attempts/month at these rates.
                    </p>
                {/if}
            </div>
        {/each}
        <div
            class="space-y-2 rounded-b-xl border-t bg-muted/30 px-4 py-3 text-xs text-muted-foreground"
        >
            {#if basis === "plan"}
                <p>
                    {d.cost_assumptions.state === "stale"
                        ? "Charges changed. Review the cost plan again."
                        : d.monthly_attempts
                          ? `Projected at ${d.monthly_attempts.toLocaleString()} attempts/month including setup, hosting and review.`
                          : "Enter training, hosting and operating costs to project monthly spend."}
                </p>
                <Button
                    variant="link"
                    class="h-auto p-0 text-xs"
                    onclick={() => openWorkflowCosts(studio, id)}
                >
                    Open cost plan
                </Button>
            {:else}
                <p>
                    {basis === "tokens"
                        ? "Estimates use token counts and configured rates."
                        : "Recorded charges require a settled ledger."} Hosting and
                    training are separate.
                </p>
            {/if}
            <details>
                <summary class="cursor-pointer">What counted</summary>
                <p class="py-2">
                    All measured attempts count toward cost. Only correct
                    replies within {d.deadline_ms.toLocaleString()} ms count as successes.
                    Rollout time excludes queueing and verification. Repeats share
                    the same {d.tasks_per_model} tasks. Warm-up is separate.
                </p>
                {#each d.rows as row (row.model)}
                    {@const price = row.prices[basis]}
                    <p class="break-words">
                        {modelLabel(row.model)} · {measurementCost(
                            price.total_usd,
                        )}
                        {basis === "plan" ? "per month" : "measured"}{basis !==
                        "plan"
                            ? " · " +
                              measurementCost(price.warmup_usd) +
                              " warm-up"
                            : ""}
                    </p>
                {/each}
            </details>
        </div>
    {/if}
</section>
