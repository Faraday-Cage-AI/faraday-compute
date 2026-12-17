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
    <div
        class="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-sm"
    >
        <label class="flex items-center gap-2 text-xs">
            Traffic
            <select
                class="rounded-md border border-input bg-background p-2"
                value={which}
                onchange={(e) => (windowId = e.currentTarget.value)}
            >
                {#each choices as choice (choice)}<option value={choice}>
                        {label(choice)}
                    </option>{/each}
            </select>
        </label>
        <div class="text-xs text-muted-foreground">
            AWS Lambda · 128 MB Arm · {fmt(picked.requests, 0)} synthetic requests
            per model
        </div>
    </div>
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
    <div class="space-y-3 border-t p-4 text-xs">
        <div class="flex flex-wrap items-baseline gap-2">
            <h3 class="text-sm font-semibold">{label(picked.model)}</h3>
            <span>
                {fmt(picked.correct, 0)} of {fmt(picked.requests, 0)} correct · {fmt(
                    picked.rps,
                    1,
                )} req/s
            </span>
            <span class="text-muted-foreground">
                · {picked.meets_cost_target
                    ? "Meets cost target"
                    : "Below target margin"}
            </span>
        </div>
        <div class="grid grid-cols-2 gap-3 tabular-nums lg:grid-cols-4">
            {#each [["AWS usage", "$" + fmt(picked.variable_usd, 7)], ["Allocated overhead", "$" + fmt(picked.overhead_usd, 6)], ["Serving cost", "$" + fmt(picked.cost_usd, 6)], ["Revenue at half price", "$" + fmt(picked.revenue_usd, 6)]] as item (item[0])}
                <div>
                    <div class="text-muted-foreground">{item[0]}</div>
                    <div class="mt-1 text-base font-medium">{item[1]}</div>
                </div>
            {/each}
        </div>
        <p class="rounded-lg bg-muted/50 p-3 leading-relaxed">
            {#if peers.length}
                Sharing the assumed {"$" + fmt(other, 4)}/h with {peers
                    .map((x) => label(x.model))
                    .join(", ")} gives <strong>{percent(picked.margin)}</strong>
                margin. With all overhead assigned to this model, margin would be
                <strong>{percent(picked.standalone_margin)}</strong>.
            {:else}
                This model carries the full {"$" + fmt(other, 4)}/h overhead
                assumption.
            {/if}
            {#if picked.max_other_hour >= 0}The 70% target allows up to {"$" +
                    fmt(picked.max_other_hour, 4)}/h in total overhead at this
                load.{:else}Even zero overhead misses the target.{/if}
        </p>
        <p class="leading-relaxed text-muted-foreground">
            These fixed schemas use scores computed offline from the trained
            model. No GPU runs per request. Client times include queueing and
            network. The GPU table uses worker times. Prices use the original
            visible text. Training is separate.
        </p>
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
            </div>
        </details>
    </div>
{/if}
