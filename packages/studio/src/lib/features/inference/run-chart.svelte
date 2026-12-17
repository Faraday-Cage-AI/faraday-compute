<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import Copy from "@lucide/svelte/icons/copy";
    import Check from "@lucide/svelte/icons/check";
    import ArrowDown from "@lucide/svelte/icons/arrow-down";
    import {
        axes,
        costLabel,
        detail,
        difference,
        comparisonPrompt,
        marginTarget,
        discountedMargin,
        type Limits,
        type Row,
    } from "./comparison.ts";

    let {
        rows,
        select,
        criteria,
        study,
        workspace,
        tenant,
    }: {
        rows: Row[];
        select: (id: string) => void;
        criteria: Limits;
        study: string;
        workspace: string;
        tenant: string;
    } = $props();

    let width = $state(0);
    let preference = $state<"cost" | "latency">();
    const axis = $derived(
        preference ?? (criteria.rank_by === "cost" ? "cost" : "latency"),
    );
    let extra = $state<number>();
    let comparator = $state<number>();
    const priced = $derived(
        rows.filter((row) => row.warm_usd_per_1000_correct !== null),
    );
    const cost = $derived(axis === "cost" && priced.length >= 2);
    const choices = $derived(cost ? priced : rows);
    const scale = $derived(axes(choices, cost));
    const canvas = $derived(Math.max(width, 270));
    const intervals = $derived(canvas < 440 ? 2 : 4);
    const key = (row: Row) => row.run_id + "-" + row.path;
    const samePath = $derived(choices.every((r) => r.path === choices[0].path));
    function label(row: Row) {
        return samePath ? row.model : row.model + " · " + row.path;
    }
    let primary = $state("");
    let baseline = $state("");
    const selected = $derived(
        choices.find((r) => key(r) === primary) ?? choices[0],
    );
    const others = $derived(choices.filter((r) => r !== selected));
    const reference = $derived(
        others.find((r) => key(r) === baseline) ?? others[0],
    );
    function inspect(row: Row) {
        // Selecting the baseline swaps the pair. A third point keeps the baseline fixed.
        baseline = key(row === reference ? selected : reference);
        primary = key(row);
    }
    function measure(row: Row) {
        return cost ? row.warm_usd_per_1000_correct! : row.p95_ms;
    }
    const left = 55;
    const x = (row: Row) => left + scale.x(measure(row)) * (canvas - left - 37);
    const y = (row: Row) => 26 + scale.y(row.accuracy_pct) * 164;
    function tick(t: number) {
        const n = scale.tick(t);
        return cost
            ? costLabel(n)
            : n.toLocaleString("en-US", { maximumSignificantDigits: 3 });
    }
    const metrics = $derived([
        {
            title: "Accuracy",
            value: selected.accuracy_pct.toFixed(2) + "%",
            base: reference.accuracy_pct.toFixed(2) + "%",
            delta: difference(selected.accuracy_pct, reference.accuracy_pct),
        },
        {
            title: "p95 latency",
            value: latency(selected),
            base: latency(reference),
            delta: difference(selected.p95_ms, reference.p95_ms, true),
        },
        {
            title: "Warm cost / 1k correct",
            value: costLabel(selected.warm_usd_per_1000_correct),
            base: costLabel(reference.warm_usd_per_1000_correct),
            delta: difference(
                selected.warm_usd_per_1000_correct,
                reference.warm_usd_per_1000_correct,
                true,
            ),
        },
    ]);
    function latency(row: Row) {
        return (
            row.p95_ms.toLocaleString("en-US", {
                maximumSignificantDigits: 5,
            }) + " ms"
        );
    }
    const balance = $derived(
        marginTarget(selected.warm_usd_per_1000_correct, extra ?? 0),
    );
    const discount = $derived(
        discountedMargin(
            selected.warm_usd_per_1000_correct,
            extra ?? 0,
            comparator,
        ),
    );
    function caption(row: Row) {
        return [
            row.model,
            row.path,
            row.accuracy_pct.toFixed(2) + "%",
            latency(row),
            costLabel(row.warm_usd_per_1000_correct),
        ].join(" · ");
    }
    const prompt = $derived(
        comparisonPrompt(
            window.location.origin,
            workspace,
            tenant,
            study,
            criteria,
            [selected, reference],
        ),
    );
    let copied = $state("");
    let failed = $state("");
    async function copy() {
        const value = prompt;
        if (!value) return;
        copied = failed = "";
        try {
            await navigator.clipboard.writeText(value);
            copied = value;
        } catch {
            failed = value;
        }
    }
</script>

<div
    class="grid min-w-0 gap-6 @min-[58rem]:grid-cols-[minmax(0,1fr)_30rem] @min-[58rem]:gap-10"
>
    <div class="min-w-0 pt-1" bind:clientWidth={width}>
        <div class="flex flex-wrap items-center justify-between gap-1 text-sm">
            <h3 class="font-medium">
                Accuracy{#if samePath}<span
                        class="ml-2 font-normal text-muted-foreground"
                    >
                        · {selected.path}
                    </span>{/if}
            </h3>
            <div role="group" aria-label="Horizontal axis" class="flex gap-1">
                <Button
                    variant="ghost"
                    size="sm"
                    aria-pressed={!cost}
                    onclick={() => (preference = "latency")}
                    class="rounded-full text-muted-foreground aria-pressed:bg-muted aria-pressed:text-foreground"
                >
                    Latency
                </Button>
                <Button
                    variant="ghost"
                    size="sm"
                    disabled={priced.length < 2}
                    aria-pressed={cost}
                    onclick={() => (preference = "cost")}
                    class="rounded-full text-muted-foreground aria-pressed:bg-muted aria-pressed:text-foreground"
                >
                    Cost
                </Button>
            </div>
        </div>
        <svg
            role="group"
            aria-label={cost
                ? "Accuracy by warm cost"
                : "Accuracy by p95 latency"}
            class="w-full overflow-visible text-xs tabular-nums"
            viewBox={"0 0 " + canvas + " 222"}
        >
            {#each [0, 0.25, 0.5, 0.75, 1] as n (n)}
                <line
                    x1={left}
                    x2={canvas - 37}
                    y1={26 + n * 164}
                    y2={26 + n * 164}
                    stroke="var(--border)"
                    stroke-dasharray={n === 1 ? undefined : "3 3"}
                />
                <text
                    x={left - 10}
                    y={30 + n * 164}
                    text-anchor="end"
                    fill="var(--muted-foreground)"
                >
                    {scale.score(n)}%
                </text>
            {/each}
            {#each Array.from({ length: intervals + 1 }, (_, i) => i) as i (i)}
                <text
                    x={left + (i / intervals) * (canvas - left - 37)}
                    y="213"
                    text-anchor="middle"
                    fill="var(--muted-foreground)"
                >
                    {tick(i / intervals)}
                </text>
            {/each}
            <line
                x1={x(selected)}
                y1={y(selected)}
                x2={x(reference)}
                y2={y(reference)}
                stroke="var(--primary)"
                stroke-dasharray="3 4"
                stroke-opacity=".48"
            />
            {#each choices as row (key(row))}
                {@const active = row === selected}
                {@const base = row === reference}
                <g
                    role="button"
                    tabindex="0"
                    aria-label={"Inspect " + caption(row)}
                    aria-pressed={active}
                    onclick={() => inspect(row)}
                    onkeydown={(event) => {
                        if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            inspect(row);
                        }
                    }}
                    class="point"
                    transform={"translate(" + x(row) + " " + y(row) + ")"}
                >
                    <title>{caption(row)}</title>
                    <circle r="12" fill="transparent" class="focus" />
                    <circle
                        r={active ? 6 : 5}
                        fill={active
                            ? "var(--primary)"
                            : base
                              ? "var(--background)"
                              : "#a09f99"}
                        stroke={base ? "var(--primary)" : "var(--background)"}
                        stroke-width="2"
                    />
                    {#if active}<circle
                            r="10"
                            fill="var(--primary)"
                            opacity=".13"
                        />{/if}
                </g>
            {/each}
            {#each choices as row (key(row))}
                {#if row !== selected && row !== reference && choices.length <= 6 && row.model.length <= 16 && canvas > 440 && choices.every((r) => r === row || Math.abs(x(r) - x(row)) > 135 || Math.abs(y(r) - y(row)) > 48)}
                    <text
                        x={x(row)}
                        y={y(row) - 12}
                        text-anchor={x(row) > canvas / 2 ? "end" : "start"}
                        class="pointer-events-none"
                        stroke="var(--background)"
                        stroke-width="4"
                        paint-order="stroke"
                        fill="var(--muted-foreground)"
                    >
                        {row.model}
                    </text>
                {/if}
            {/each}
            {#each [selected, reference] as row, i (key(row))}
                {@const right = x(row) > canvas / 2}
                {@const above =
                    i === 0
                        ? y(selected) <= y(reference)
                        : y(reference) < y(selected)}
                <text
                    x={x(row)}
                    y={Math.min(195, y(row) + (above ? -13 : 22))}
                    text-anchor={right ? "end" : "start"}
                    class="pointer-events-none font-medium"
                    stroke="var(--background)"
                    stroke-width="4"
                    paint-order="stroke"
                    fill={i === 0 ? "var(--primary)" : "var(--foreground)"}
                >
                    {row.model.length > 20
                        ? row.model.slice(0, 18) + "…"
                        : row.model}
                </text>
            {/each}
        </svg>
        <p class="mt-1 text-center text-xs text-muted-foreground">
            {cost
                ? "Warm USD per 1,000 correct answers"
                : "p95 latency (ms)"}{scale.log ? " · log scale" : ""}
            {#if cost && choices.length !== rows.length}
                · {rows.length - choices.length} unpriced hidden{/if}
        </p>
    </div>
    <div
        class="flex min-w-0 flex-col gap-4 @min-[58rem]:border-l @min-[58rem]:pl-9"
    >
        <div class="grid grid-cols-2 gap-4">
            {#each [selected, reference] as row, index (index)}
                <div class="min-w-0">
                    <label class="flex min-w-0 items-center gap-2">
                        <span class="sr-only">
                            {index ? "Compare to" : "Inspect"}
                        </span>
                        <span
                            class={[
                                "size-2.5 shrink-0 rounded-full border-[1.5px] border-primary",
                                !index && "bg-primary",
                            ]}
                        ></span>
                        <select
                            class="min-w-0 flex-1 truncate rounded-md bg-transparent py-1.5 pr-1 text-base font-semibold tracking-tight hover:bg-muted focus-visible:ring-2 focus-visible:ring-primary"
                            value={key(row)}
                            onchange={(e) => {
                                const value = e.currentTarget.value;
                                if (index) baseline = value;
                                else
                                    inspect(
                                        choices.find((r) => key(r) === value)!,
                                    );
                            }}
                        >
                            {#each index ? others : choices as item (key(item))}
                                <option value={key(item)}>{label(item)}</option>
                            {/each}
                        </select>
                    </label>
                    <p
                        class={[
                            "mt-2 text-[clamp(1.65rem,4cqw,2.5rem)] leading-tight font-semibold tracking-[-0.045em] tabular-nums",
                            !index && "text-primary",
                        ]}
                    >
                        {row.accuracy_pct.toFixed(2)}<span
                            class="ml-0.5 text-[.72em]"
                        >
                            %
                        </span>
                    </p>
                    <p class="mt-1 text-xs text-muted-foreground tabular-nums">
                        {row.correct.toLocaleString()} of {row.attempts.toLocaleString()}
                        correct
                    </p>
                </div>
            {/each}
        </div>
        <dl
            class="text-sm tabular-nums"
            aria-live="polite"
            aria-label="Selected run compared with baseline"
        >
            {#each metrics as item, index (item.title)}
                {#if index !== 2 || selected.warm_usd_per_1000_correct !== null || reference.warm_usd_per_1000_correct !== null}
                    <div class="border-t py-3">
                        <div
                            class="flex flex-wrap items-baseline justify-between gap-1"
                        >
                            <dt class="text-muted-foreground">{item.title}</dt>
                            <dd class="font-medium">
                                {#if item.delta}{item.delta}{:else}—{/if}
                            </dd>
                        </div>
                        <dd
                            class={index === 0
                                ? "sr-only"
                                : "mt-1 grid grid-cols-2 gap-4 font-medium"}
                        >
                            <span>
                                <span class="sr-only">
                                    Selected
                                </span>{item.value}
                            </span>
                            <span>
                                <span class="sr-only">
                                    Baseline
                                </span>{item.base}
                            </span>
                        </dd>
                    </div>
                {/if}
            {/each}
        </dl>
        <details class="border-t pt-3 text-sm">
            <summary class="cursor-pointer font-medium">Run details</summary>
            <div
                class="mt-2 space-y-2 text-xs leading-relaxed text-muted-foreground"
            >
                {#each [selected, reference] as row (key(row))}
                    <p class="wrap-anywhere">
                        <span class="font-medium text-foreground">
                            {row.model} · {row.path}
                        </span><br />{detail(row)}
                    </p>
                {/each}
            </div>
        </details>
        {#if selected.warm_usd_per_1000_correct !== null}
            <details class="border-t pt-2 text-sm">
                <summary class="cursor-pointer font-medium">
                    Price for a 70% margin
                </summary>
                <div class="mt-2 grid gap-2 text-xs leading-relaxed">
                    <label
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        Other costs per 1,000 correct (USD)
                        <input
                            type="number"
                            min="0"
                            step="any"
                            placeholder="0"
                            bind:value={extra}
                            class="w-24 rounded-md border bg-background p-1.5"
                        />
                    </label>
                    <label
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        Competitor price per 1,000 correct (USD)
                        <input
                            type="number"
                            min="0"
                            step="any"
                            placeholder="Optional"
                            bind:value={comparator}
                            class="w-24 rounded-md border bg-background p-1.5"
                        />
                    </label>
                    {#if balance}
                        <dl aria-live="polite" class="grid gap-1 tabular-nums">
                            {#if discount}
                                <div
                                    class="flex flex-wrap justify-between gap-1"
                                >
                                    <dt>Price at 50% off</dt>
                                    <dd>{costLabel(discount.price)}</dd>
                                </div>
                                <div
                                    class="flex flex-wrap justify-between gap-1"
                                >
                                    <dt>Estimated margin</dt>
                                    <dd class="font-semibold">
                                        {discount.pct.toLocaleString("en-US", {
                                            maximumFractionDigits: 2,
                                        })}%
                                    </dd>
                                </div>
                                <div
                                    class="flex flex-wrap justify-between gap-1"
                                >
                                    <dt>
                                        {discount.remaining < 0
                                            ? "Cost above target"
                                            : "Room for other costs"}
                                    </dt>
                                    <dd>
                                        {costLabel(
                                            Math.abs(discount.remaining),
                                        )}
                                    </dd>
                                </div>
                            {:else if comparator != null}
                                <p role="alert">
                                    Enter a positive competitor price.
                                </p>
                            {:else}
                                <div
                                    class="flex flex-wrap justify-between gap-1"
                                >
                                    <dt>Price per 1,000 correct</dt>
                                    <dd class="font-semibold">
                                        {costLabel(balance.price)}
                                    </dd>
                                </div>
                                <div
                                    class="flex flex-wrap justify-between gap-1"
                                >
                                    <dt>Reference price for 50% off</dt>
                                    <dd class="font-semibold">
                                        ≥ {costLabel(balance.reference)}
                                    </dd>
                                </div>
                            {/if}
                        </dl>
                    {:else}
                        <p role="alert">Enter a nonnegative cost.</p>
                    {/if}
                    <p class="text-muted-foreground">
                        Warm compute plus other costs. Use the same tasks and
                        scoring for both prices.
                    </p>
                </div>
            </details>
        {/if}
        <div class="mt-auto flex flex-wrap items-center gap-2">
            <Button
                size="sm"
                class="rounded-full bg-foreground px-4 text-background hover:bg-foreground/85"
                onclick={() => select(selected.run_id)}
            >
                View run <ArrowDown />
            </Button>
            {#if prompt}
                <Button size="sm" variant="ghost" onclick={copy}>
                    {#if copied === prompt}<Check />Copied{:else}<Copy />Copy
                        for MCP{/if}
                </Button>
            {/if}
        </div>
        {#if prompt && failed === prompt}<p role="status" class="text-xs">
                Select the prompt to copy it manually.
            </p>
            <pre
                class="min-w-0 rounded-lg border bg-background p-2 text-xs wrap-anywhere whitespace-pre-wrap select-text">{prompt}</pre>{/if}
    </div>
</div>

<style>
    .point {
        cursor: pointer;
        outline: none;
    }
    .point:hover .focus,
    .point:focus-visible .focus {
        stroke: var(--primary);
        stroke-width: 1.5;
    }
    @media (prefers-reduced-motion: no-preference) {
        .point circle {
            transition:
                fill 150ms,
                r 150ms;
        }
    }
</style>
