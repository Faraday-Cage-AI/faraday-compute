<script lang="ts">
    import TryHead from "./try-head.svelte";
    import { fmt, label } from "./replay.ts";
    import {
        percent,
        preferred,
        rank,
        show,
        stats,
        type Key,
        type FunctionRow,
    } from "./on-demand.ts";
    let {
        records,
        other,
        build,
        installed = [],
        predict,
        predictBatch,
    }: {
        records: FunctionRow[];
        other: number;
        build: number;
        installed?: string[];
        predict?: (
            archive: string,
            example: Record<string, unknown>,
        ) => Promise<string>;
        predictBatch?: (
            archive: string,
            examples: Record<string, unknown>[],
        ) => Promise<string[]>;
    } = $props();
    let windowId = $state(""),
        receipt = $state(""),
        metric = $state<Key>("margin"),
        up = $state(false);
    const methods = {
        direct: "Direct",
        ensemble: "Averaged",
        expanded: "Expanded",
    };
    const keys = Object.keys(stats) as Key[];
    const choices = $derived(
        records
            .map((x) => x.traffic)
            .filter((t, i, all) => all.indexOf(t) === i),
    );
    const which = $derived(
        choices.includes(windowId)
            ? windowId
            : choices.includes("original-32")
              ? "original-32"
              : choices[0],
    );
    const rows = $derived(
        rank(
            records.filter((x) => x.traffic === which),
            metric,
            up,
        ),
    );
    const picked = $derived(preferred(rows, receipt));
    const peers = $derived(
        rows.filter(
            (x) => x.group === picked?.group && x.receipt !== picked?.receipt,
        ),
    );
    function sort(k: Key) {
        up = k === metric ? !up : !["margin", "accuracy"].includes(k);
        metric = k;
    }
</script>

{#if picked}
    {@const maxCost = Math.max(picked.cost_usd, picked.cost_limit_usd)}
    <div
        class="flex flex-wrap items-center justify-between gap-2 px-5 pt-5 text-sm"
    >
        <div class="flex flex-wrap items-baseline gap-x-2 gap-y-1">
            <h3 class="font-semibold">{label(picked.model)}</h3>
            <span class="text-xs text-muted-foreground">
                {methods[picked.method]} · AWS Lambda · 128 MB Arm
            </span>
        </div>
        {#if choices.length > 1}
            <label class="flex min-w-0 items-center gap-2 text-xs">
                Traffic
                <select
                    class="min-w-0 rounded-md border border-input bg-background p-2"
                    value={which}
                    onchange={(e) => (windowId = e.currentTarget.value)}
                >
                    {#each choices as choice (choice)}<option value={choice}>
                            {label(choice)}
                        </option>{/each}
                </select>
            </label>
        {:else}
            <span class="text-xs text-muted-foreground">{label(which)}</span>
        {/if}
    </div>
    <dl
        class="grid grid-cols-2 gap-5 px-5 py-5 text-xs tabular-nums md:grid-cols-4"
    >
        {#each [["Est. margin", percent(picked.margin), !picked.revenue_usd ? "No billable answers" : picked.meets_cost_target ? "Meets cost target" : "Below target margin"], ["Cost / 1k correct", show(picked, "usd_per_1000_correct"), "At " + fmt(picked.rps, 1) + " req/s"], ["Exact accuracy", percent(picked.accuracy), fmt(picked.correct, 0) + " of " + fmt(picked.requests, 0) + " correct"], ["p95 latency", show(picked, "p95_ms"), "Median " + show(picked, "p50_ms")]] as item (item[0])}
            <div>
                <dt class="text-muted-foreground">{item[0]}</dt>
                <dd
                    class="mt-1 text-lg font-semibold tracking-tight sm:text-xl lg:text-2xl"
                >
                    {item[1]}
                </dd>
                <dd class="mt-1 text-muted-foreground">{item[2]}</dd>
            </div>
        {/each}
    </dl>
    <div
        class="mx-5 grid gap-x-10 gap-y-4 border-y py-4 text-xs md:grid-cols-2"
    >
        <div class="space-y-2 tabular-nums">
            <div class="flex justify-between gap-2">
                Serving cost<strong>{"$" + fmt(picked.cost_usd, 7)}</strong>
            </div>
            <div
                class="flex h-2 overflow-hidden rounded-full bg-muted"
                aria-hidden="true"
            >
                {#if maxCost > 0}
                    <span
                        class="bg-primary"
                        style:width={(100 * picked.variable_usd) / maxCost +
                            "%"}
                    ></span>
                    <span
                        class="bg-primary/35"
                        style:width={(100 * picked.overhead_usd) / maxCost +
                            "%"}
                    ></span>
                    <span
                        class="bg-muted-foreground"
                        style:width={(100 * picked.build_usd) / maxCost + "%"}
                    ></span>
                {/if}
            </div>
            <div class="flex justify-between gap-2 pt-1">
                Limit at 70% margin<strong>
                    {"$" + fmt(picked.cost_limit_usd, 7)}
                </strong>
            </div>
            <div
                class="h-2 overflow-hidden rounded-full bg-muted"
                aria-hidden="true"
            >
                <div
                    class="h-full bg-foreground/75"
                    style:width={maxCost > 0
                        ? (100 * picked.cost_limit_usd) / maxCost + "%"
                        : "0%"}
                ></div>
            </div>
        </div>
        <dl class="space-y-2 tabular-nums">
            {#each [["AWS usage", picked.variable_usd, "bg-primary"], ["Allocated overhead", picked.overhead_usd, "bg-primary/35"], ["Model build", picked.build_usd, "bg-muted-foreground"], ["Revenue at half price", picked.revenue_usd, ""]] as item (item[0])}
                {#if item[0] !== "Model build" || picked.build_usd > 0}
                    <div class="flex justify-between gap-x-2">
                        <dt
                            class="flex items-center gap-2 text-muted-foreground"
                        >
                            <span
                                aria-hidden="true"
                                class={"size-2 rounded-full " + item[2]}
                            ></span>{item[0]}
                        </dt>
                        <dd class="font-medium">
                            {"$" + fmt(Number(item[1]), 7)}
                        </dd>
                    </div>
                {/if}
            {/each}
        </dl>
    </div>
    <div class="space-y-3 px-5 py-4 text-xs">
        {#if picked.revenue_usd}
            <p class="leading-relaxed">
                {#if picked.max_other_hour >= 0}
                    Overhead limit <strong>
                        {"$" + fmt(picked.max_other_hour, 4)}/h
                    </strong>
                    at this load.
                {:else}
                    AWS usage and build cost exceed the limit even with zero
                    overhead.
                {/if}
                {#if !picked.meets_cost_target && picked.required_rps != null}
                    Projected rate for 70% margin is
                    <strong>
                        {fmt(Math.ceil(picked.required_rps * 10) / 10)} req/s
                    </strong>
                    at the same batch size and request mix.
                {/if}
            </p>
        {/if}
        <details>
            <summary class="cursor-pointer font-medium">
                Overhead and billing
            </summary>
            <div class="mt-2 space-y-2 leading-relaxed">
                <p>
                    {#if peers.length}
                        {label(picked.model)} shares {"$" + fmt(other, 4)}/h
                        with {peers.map((x) => label(x.model)).join(", ")}. With
                        all overhead assigned to this model, margin would be
                        <strong>{percent(picked.standalone_margin)}</strong>.
                    {:else}
                        This model carries the full {"$" + fmt(other, 4)}/h
                        overhead.
                    {/if}
                </p>
                {#if picked.max_overhead_per_million_calls != null}
                    <p>
                        Replacing hourly overhead with usage fees allows up to
                        <strong>
                            {"$" +
                                fmt(picked.max_overhead_per_million_calls, 4)} per
                            million calls
                        </strong>. This counts {fmt(
                            picked.calls + picked.throttles,
                            0,
                        )} attempts including throttles.
                    </p>
                {/if}
                <p class="text-muted-foreground">
                    This CPU reader uses scores from the trained model. Client
                    times include queueing and network delay. GPU times cover
                    the worker. Prices use visible text and exclude training.
                </p>
            </div>
        </details>
        {#if predict && installed.includes(picked.archive)}
            {#key picked.archive}
                <TryHead
                    model={picked.model}
                    archive={picked.archive}
                    {predict}
                    {predictBatch}
                />
            {/key}
        {/if}
        <details>
            <summary class="cursor-pointer font-medium">
                AWS usage and accuracy
            </summary>
            <div class="mt-2 space-y-2 leading-relaxed">
                <p>
                    {fmt(picked.calls, 0)} calls · {picked.cold} cold starts · {picked.throttles}
                    throttles · {picked.failures} failed requests · {fmt(
                        picked.handler_p95_ms,
                        2,
                    )} ms handler p95
                </p>
                <p>
                    Requests {"$" + fmt(picked.requests_usd, 8)} · Duration {"$" +
                        fmt(picked.duration_usd, 8)} · Estimated transfer {"$" +
                        fmt(picked.transfer_usd, 8)}. Offline build {fmt(
                        picked.compile_s,
                    )} s. {build === 0
                        ? "Build cost excluded."
                        : "Allocated build cost $" +
                          fmt(picked.build_usd, 7) +
                          "."}
                </p>
                {#if picked.method !== "direct"}<p>
                        Direct scores got {fmt(picked.direct_correct, 0)} correct
                        locally. {picked.method === "expanded"
                            ? "Averaging shifted and rescaled inputs"
                            : "Averaging equivalent inputs"} got {fmt(
                            picked.correct,
                            0,
                        )} correct on AWS.
                    </p>{/if}
                <ul class="grid gap-1 sm:grid-cols-2">
                    {#each Object.entries(picked.tasks) as [task, row] (task)}
                        <li>
                            {label(task)} · {row.correct}/{row.requests} correct ·
                            {row.unsafe} false positives
                        </li>
                    {/each}
                </ul>
                {#if rows.length === 1}{@render metrics()}{/if}
            </div>
        </details>
    </div>
    {#if rows.length > 1}
        {@render metrics()}
    {/if}
{/if}

{#snippet metrics()}
    <div class="overflow-x-auto">
        <table class="w-full text-right text-xs whitespace-nowrap tabular-nums">
            <caption class="sr-only">
                On-demand serving. Select a row to inspect its measured charges
                and overhead.
            </caption>
            <thead class="text-muted-foreground">
                <tr>
                    {#each keys as k (k)}
                        <th
                            scope="col"
                            class="px-3 py-3 font-medium first:text-left"
                            aria-sort={metric === k
                                ? up
                                    ? "ascending"
                                    : "descending"
                                : "none"}
                        >
                            <button onclick={() => sort(k)}>
                                {stats[k]}{metric === k
                                    ? up
                                        ? " ↑"
                                        : " ↓"
                                    : ""}
                            </button>
                        </th>
                    {/each}
                </tr>
            </thead>
            <tbody>
                {#each rows as row (row.receipt)}
                    <tr class="border-t" class:bg-muted={picked === row}>
                        {#each keys as k (k)}
                            <td class="px-3 py-3 first:text-left">
                                {#if k === "model"}
                                    <button
                                        class="text-left font-medium text-primary underline-offset-4 hover:underline"
                                        aria-pressed={picked === row}
                                        onclick={() => (receipt = row.receipt)}
                                    >
                                        {label(row.model)} · {methods[
                                            row.method
                                        ]}
                                        <span class="sr-only">
                                            · {row.checkpoints} active
                                        </span>
                                    </button>
                                {:else if k === "margin"}
                                    <strong>{show(row, k)}</strong>
                                {:else}{show(row, k)}{/if}
                            </td>
                        {/each}
                    </tr>
                {/each}
            </tbody>
        </table>
    </div>
{/snippet}
