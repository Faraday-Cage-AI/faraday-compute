<script lang="ts">
    import { onMount, untrack } from "svelte";
    import { checkpointTraining } from "./session.ts";
    import CheckpointPlan from "./checkpoint-plan.svelte";
    import EvaluationDifferences from "./evaluation-differences.svelte";
    import { displayAccount } from "#lib/features/training/customer-compute.ts";
    import { ApiError } from "#lib/api/errors.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { distinguish, modelName, modelChoice } from "./identity.ts";
    import {
        accuracy,
        matchedRows,
        maxCandidates,
        ms,
        points,
        price,
        readTable,
        recordedPrice,
        reasonText,
        type CheckpointOrder,
        type Comparison,
        type Observation,
    } from "./comparison.ts";
    import type { TrainedModel } from "./types.ts";

    let {
        choices,
        initial,
        initialCandidate,
        complete,
        useLatest,
        current,
        unavailable,
        pair,
    }: {
        choices: TrainedModel[];
        initial: string;
        initialCandidate: string;
        complete: boolean;
        useLatest: boolean;
        current: () => boolean;
        unavailable: () => void;
        pair: (baseline: string, candidate: string, latest: boolean) => void;
    } = $props();
    const studio = useStudio();
    const labels = $derived(distinguish(choices, modelName));
    const name = (m: TrainedModel) => modelChoice(m, labels.get(m.id));
    const label = (id: string) => name(choices.find((m) => m.id === id)!);
    const training = (id: string) =>
        checkpointTraining(choices.find((m) => m.id === id));
    const first = untrack(
        () =>
            choices.find((m) => m.id === initial) ??
            choices[choices.length - 1],
    );
    let reference = $state(first.id);
    let selected = $state(
        untrack(() => {
            const others = choices.filter((m) => m.id !== first.id);
            return complete && others.length <= maxCandidates
                ? others.map((m) => m.id)
                : others
                      .filter((m) => m.id === initialCandidate)
                      .map((m) => m.id);
        }),
    );
    let editing = $state(untrack(() => selected.length < 2));
    let latest = $state(untrack(() => useLatest));
    let sort = $state<CheckpointOrder>("accuracy");
    let rows = $state.raw<Comparison[]>([]);
    let pending = $state(false);
    let failed = $state(false);
    let active: AbortController | undefined;
    const matched = $derived(matchedRows(rows, sort));
    const charges = $derived(
        !!rows[0]?.baseline.scores?.serving_charge ||
            matched.some((r) => r.candidate.scores?.serving_charge),
    );
    const canRankCharges = (data: Comparison[]) =>
        data.some(
            (r) =>
                r.difference &&
                r.candidate.scores?.recorded_usd_per_correct != null,
        );
    const unmatched = $derived(rows.filter((r) => !r.difference));
    function reset() {
        active?.abort();
        pending = false;
        failed = false;
        rows = [];
    }

    async function refresh() {
        reset();
        if (!current() || selected.length < 2) return;
        const controller = new AbortController();
        active = controller;
        const { signal } = controller;
        pending = true;
        editing = false;
        try {
            const baseline = choices.find((m) => m.id === reference)!;
            const models = selected.map((id) =>
                choices.find((m) => m.id === id)!,
            );
            const data = await readTable(
                studio,
                baseline,
                models,
                latest,
                signal,
            );
            if (current() && !signal.aborted) {
                if (
                    sort === "recorded_usd_per_correct" &&
                    !canRankCharges(data)
                )
                    sort = "accuracy";
                rows = data;
            }
        } catch (e) {
            if (signal.aborted || !current()) return;
            if (
                e instanceof ApiError &&
                [401, 403, 404, 409].includes(e.status ?? 0)
            ) {
                unavailable();
                return;
            }
            failed = true;
        } finally {
            if (!signal.aborted && current()) pending = false;
        }
    }
    function changeReference(id: string) {
        selected = selected.map((x) => (x === id ? reference : x));
        reference = id;
        reset();
        if (!editing) void refresh();
    }
    onMount(() => {
        if (!editing) void refresh();
        return () => active?.abort();
    });
</script>

<div class="grid min-w-0 gap-3">
    <div class="flex flex-wrap items-end gap-2">
        <label class="grid min-w-0 flex-1 basis-36 gap-1.5 text-sm font-medium">
            Baseline
            <NativeSelect.Root
                class="w-full min-w-0"
                value={reference}
                onchange={(e) => changeReference(e.currentTarget.value)}
            >
                {#each choices as model (model.id)}
                    <NativeSelect.Option value={model.id}>
                        {name(model)}
                    </NativeSelect.Option>
                {/each}
            </NativeSelect.Root>
        </label>
        {#if !editing && choices.length > 3}
            <Button
                variant="outline"
                size="sm"
                onclick={() => {
                    reset();
                    editing = true;
                }}
            >
                Choose checkpoints
            </Button>
        {/if}
    </div>
    {#if editing}
        <fieldset class="grid min-w-0 gap-2 text-sm">
            <legend class="mb-2">
                Choose 2 to {maxCandidates} candidates · {selected.length} selected
            </legend>
            <div
                class="grid max-h-60 gap-1 overflow-auto rounded-md border p-2"
            >
                {#each choices as m (m.id)}
                    {#if m.id !== reference}
                        <label class="flex min-w-0 items-center gap-2 py-1">
                            <input
                                type="checkbox"
                                value={m.id}
                                bind:group={selected}
                                disabled={selected.length >= maxCandidates &&
                                    !selected.includes(m.id)}
                            />
                            <span class="min-w-0 break-words">{name(m)}</span>
                        </label>
                    {/if}
                {/each}
            </div>
        </fieldset>
        <Button size="sm" disabled={selected.length < 2} onclick={refresh}>
            Compare selected
        </Button>
    {:else if pending}
        <p role="status" class="text-sm">Checking saved evaluations…</p>
    {:else if failed}
        <div role="alert" class="text-sm">
            Couldn’t verify all selected checkpoints.
            <Button size="sm" variant="link" onclick={refresh}>
                Retry comparison
            </Button>
        </div>
    {:else if rows.length}
        {@const baseline = rows[0].baseline}
        {#if latest || baseline.has_recheck || rows.some((r) => r.candidate.has_recheck)}
            <div class="flex flex-wrap items-center justify-between gap-2">
                <strong class="text-sm">
                    {latest ? "Latest evaluations" : "Original evaluations"}
                </strong>
                <Button
                    size="sm"
                    variant="outline"
                    onclick={() => {
                        latest = !latest;
                        void refresh();
                    }}
                >
                    {latest ? "Show originals" : "Use latest rechecks"}
                </Button>
            </div>
        {/if}
        <p role="status" class="text-sm text-muted-foreground">
            {matched.length} of {rows.length} matched on test cases, settings and
            grader.
        </p>
        {#if unmatched.length}
            {#key rows}
                <CheckpointPlan {choices} {rows} {current} {unavailable} />
            {/key}
        {/if}
        {#if matched.length > 1}
            <label class="flex flex-wrap items-center gap-2 text-sm">
                Sort by
                <NativeSelect.Root bind:value={sort}>
                    <NativeSelect.Option value="accuracy">
                        Highest accuracy
                    </NativeSelect.Option>
                    <NativeSelect.Option value="estimated_usd_per_correct">
                        Lowest cost · eval only
                    </NativeSelect.Option>
                    <NativeSelect.Option
                        value="estimated_usd_per_correct_with_startup"
                    >
                        Lowest cost · with startup
                    </NativeSelect.Option>
                    {#if canRankCharges(rows)}
                        <NativeSelect.Option value="recorded_usd_per_correct">
                            Lowest recorded cost / correct
                        </NativeSelect.Option>
                    {/if}
                    <NativeSelect.Option value="p50_ms">
                        Lowest P50
                    </NativeSelect.Option>
                    <NativeSelect.Option value="p95_ms">
                        Lowest P95
                    </NativeSelect.Option>
                </NativeSelect.Root>
            </label>
        {/if}
        <div class="scores min-w-0">
            <table
                aria-label="Checkpoint results against one baseline"
                class="text-xs tabular-nums"
            >
                <thead>
                    <tr>
                        <th scope="col">Checkpoint</th><th scope="col">
                            Correct
                        </th>
                        <th scope="col">P50 / P95</th><th scope="col">
                            Cost / correct
                            <span
                                class="block font-normal text-muted-foreground"
                            >
                                Est. eval only / With startup
                            </span>
                        </th>
                    </tr>
                </thead>
                <tbody>
                    {@render score(baseline, null)}
                    {#each matched as row (row.candidate.run_id)}
                        {@render score(row.candidate, row.difference)}
                    {/each}
                </tbody>
            </table>
        </div>
        <p class="text-xs text-muted-foreground">
            Latency per {baseline.latency_unit === "case"
                ? "case"
                : "model request"}. Startup adds the cost of starting the
            endpoint once. A dash means unavailable.
            {#if charges}
                Recorded cost per correct answer uses evaluation-only sessions.
                Open a pair for session totals.{/if}
        </p>
        {#if unmatched.length}
            <section
                class="grid gap-3 text-sm"
                aria-label="Unmatched checkpoints"
            >
                <strong>Excluded from comparison</strong>
                {#each unmatched as row (row.candidate.run_id)}
                    <div class="min-w-0">
                        <p class="font-medium break-words">
                            {label(row.candidate.run_id)}
                        </p>
                        {#if training(row.candidate.run_id)}
                            <p class="text-xs text-muted-foreground">
                                {training(row.candidate.run_id)}
                            </p>
                        {/if}
                        <p class="text-muted-foreground">
                            {row.reasons.map(reasonText).join(" ")}
                        </p>
                        {#if row.reasons.includes("different_settings")}
                            <EvaluationDifferences
                                {baseline}
                                candidate={row.candidate}
                            />
                        {/if}
                        {@render inspect(row.candidate)}
                    </div>
                {/each}
            </section>
        {/if}
        <Button
            variant="outline"
            size="sm"
            class="justify-self-start"
            onclick={refresh}
        >
            Refresh results
        </Button>
    {/if}
</div>

{#snippet inspect(side: Observation)}
    <Button
        variant="link"
        size="sm"
        class="h-auto p-0 text-xs"
        aria-label="View pair for {label(side.run_id)}"
        onclick={() => pair(reference, side.run_id, latest)}
    >
        View pair
    </Button>
{/snippet}

{#snippet score(side: Observation, change: Comparison["difference"])}
    {@const s = side.scores}
    <tr class:bg-muted={!change}>
        <th scope="row">
            {#if !change}<span class="block text-muted-foreground">
                    Baseline
                </span>{/if}
            <span class="block">{label(side.run_id)}</span>
            {#if training(side.run_id)}
                <span class="block text-xs font-normal text-muted-foreground">
                    {training(side.run_id)}
                </span>
            {/if}
            {#if side.customer_compute}
                <span class="block font-normal text-muted-foreground">
                    {displayAccount(side.customer_compute)}
                </span>
            {/if}
            {#if side.run_id !== side.evaluation_run_id}<span
                    class="block text-muted-foreground"
                >
                    Recheck
                </span>{/if}
            {#if side.gate_passed === false}<span
                    class="block text-destructive"
                >
                    Failed gate
                </span>{/if}
            {#if change}
                {@render inspect(side)}
            {:else}
                <Button
                    variant="link"
                    size="sm"
                    class="h-auto p-0 text-xs"
                    onclick={() =>
                        openManagedRun(studio, { id: side.evaluation_run_id })}
                >
                    View run
                </Button>
            {/if}
        </th>
        <td>
            <span class="metric" aria-hidden="true">Correct</span>
            {#if s}
                <strong>{accuracy(side)}</strong>
                <span class="block">{s.passed} / {s.total}</span>
                {#if s.errors}
                    <span class="block text-destructive">
                        {s.errors}
                        {s.errors === 1 ? "error" : "errors"}
                    </span>
                {/if}
                {#if change}<span class="block text-muted-foreground">
                        {points(change.accuracy_points)}
                    </span>{/if}
            {:else}—{/if}
        </td>
        <td>
            <span class="metric" aria-hidden="true">P50 / P95</span>
            <span class="block">{ms(s?.p50_ms)}</span>
            <span class="block">{ms(s?.p95_ms)}</span>
        </td>
        <td>
            <span class="metric col-span-full" aria-hidden="true">
                Est. cost / correct
            </span>
            <span class="block">
                <span class="metric" aria-hidden="true">
                    Eval only
                </span>{price(s?.estimated_usd_per_correct)}
            </span>
            <span class="block">
                <span class="metric" aria-hidden="true">
                    With startup
                </span>{price(s?.estimated_usd_per_correct_with_startup)}
            </span>
            {#if charges}
                <span class="col-span-full mt-1 block">
                    <span class="block text-muted-foreground">
                        Recorded / correct
                    </span>
                    {recordedPrice(side)}
                </span>
            {/if}
        </td>
    </tr>
{/snippet}

<style>
    .scores {
        container-type: inline-size;
    }
    table {
        width: 100%;
        table-layout: fixed;
        overflow-wrap: anywhere;
    }
    th,
    td {
        padding: 0.6rem 0.35rem;
        border-bottom: 1px solid var(--border);
        text-align: right;
        vertical-align: top;
    }
    th:first-child {
        text-align: left;
        width: 30%;
    }
    th:last-child {
        width: 27%;
    }
    .metric {
        display: none;
    }
    @container (max-width: 26rem) {
        thead {
            position: absolute;
            width: 1px;
            height: 1px;
            clip-path: inset(50%);
            overflow: hidden;
        }
        table,
        tbody {
            display: block;
        }
        tr {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            border-bottom: 1px solid var(--border);
        }
        th:first-child {
            grid-column: 1/-1;
            width: auto;
        }
        th,
        td {
            border: 0;
            text-align: left;
            padding: 0.35rem;
        }
        td:last-child {
            display: grid;
            grid-column: 1/-1;
            grid-template-columns: subgrid;
            padding-inline: 0;
        }
        td:last-child > span {
            padding-inline: 0.35rem;
        }
        .metric {
            display: block;
            color: var(--muted-foreground);
            margin-bottom: 0.2rem;
        }
    }
</style>
