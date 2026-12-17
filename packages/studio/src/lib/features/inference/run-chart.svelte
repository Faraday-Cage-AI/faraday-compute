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
    const priced = $derived(
        rows.filter((row) => row.warm_usd_per_1000_correct !== null),
    );
    const cost = $derived(axis === "cost" && priced.length >= 2);
    const choices = $derived(cost ? priced : rows);
    const scale = $derived(axes(choices, cost));
    const canvas = $derived(Math.max(width, 270));
    const intervals = $derived(canvas < 440 ? 2 : 4);
    const key = (row: Row) => row.run_id + "-" + row.path;
    const label = (row: Row) => row.model + " · " + row.path;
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
            title: "Warm / 1k correct",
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
    function caption(row: Row) {
        return [
            label(row),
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

<div class="grid min-w-0 gap-5 @min-[58rem]:grid-cols-[minmax(0,1fr)_28rem]">
    <div class="min-w-0 pt-1" bind:clientWidth={width}>
        <div class="flex flex-wrap items-center justify-between gap-1 text-sm">
            <h3 class="font-medium">Accuracy</h3>
            <div role="group" aria-label="Horizontal axis" class="flex gap-1">
                <Button
                    variant="ghost"
                    size="sm"
                    aria-pressed={!cost}
                    onclick={() => (preference = "latency")}
                    class="aria-pressed:bg-accent aria-pressed:text-primary"
                >
                    Latency
                </Button>
                <Button
                    variant="ghost"
                    size="sm"
                    disabled={priced.length < 2}
                    aria-pressed={cost}
                    onclick={() => (preference = "cost")}
                    class="aria-pressed:bg-accent aria-pressed:text-primary"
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
                              ? "white"
                              : "#a09f99"}
                        stroke={base ? "var(--primary)" : "white"}
                        stroke-width="2"
                    />
                    {#if active}<circle
                            r="10"
                            fill="var(--primary)"
                            opacity=".13"
                        />{/if}
                </g>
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
                    stroke="white"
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
        <div class="mt-4 grid grid-cols-2 gap-4 border-t pt-3">
            {#each [selected, reference] as row, index (key(row))}
                <div class="min-w-0">
                    <div
                        class="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm font-medium"
                    >
                        <span class="flex min-w-0 items-center gap-2">
                            <span
                                class={[
                                    "size-2 shrink-0 rounded-full border border-primary",
                                    index === 0 && "bg-primary",
                                ]}
                            ></span>
                            <span class="min-w-0 wrap-anywhere">
                                {row.model}
                            </span>
                        </span>
                        <span
                            class="text-xs font-normal text-muted-foreground tabular-nums"
                        >
                            {row.correct.toLocaleString()}/{row.attempts.toLocaleString()}
                            correct
                        </span>
                    </div>
                    <p
                        class="mt-1 text-xs leading-relaxed wrap-anywhere text-muted-foreground"
                    >
                        {detail(row)}
                    </p>
                </div>
            {/each}
        </div>
    </div>
    <div class="flex min-w-0 flex-col gap-3 rounded-xl bg-muted/75 p-4">
        <div class="grid min-w-0 gap-2">
            <label
                class="grid grid-cols-[6rem_minmax(0,1fr)] items-center gap-1 text-xs font-medium"
            >
                <span class="inline-flex items-center gap-1.5">
                    <span class="size-2 shrink-0 rounded-full bg-primary"
                    ></span> Inspect
                </span>
                <select
                    class="min-w-0 truncate rounded-md border bg-background p-1.5 text-sm font-normal"
                    value={key(selected)}
                    onchange={(e) =>
                        inspect(
                            choices.find(
                                (r) => key(r) === e.currentTarget.value,
                            )!,
                        )}
                >
                    {#each choices as row (key(row))}<option value={key(row)}>
                            {label(row)}
                        </option>{/each}
                </select>
            </label>
            <label
                class="grid grid-cols-[6rem_minmax(0,1fr)] items-center gap-1 text-xs font-medium"
            >
                <span class="inline-flex items-center gap-1.5">
                    <span
                        class="size-2 shrink-0 rounded-full border border-primary"
                    ></span> Compare to
                </span>
                <select
                    class="min-w-0 truncate rounded-md border bg-background p-1.5 text-sm font-normal"
                    value={key(reference)}
                    onchange={(e) => (baseline = e.currentTarget.value)}
                >
                    {#each others as row (key(row))}<option value={key(row)}>
                            {label(row)}
                        </option>{/each}
                </select>
            </label>
        </div>
        <dl
            class="grid gap-2 text-sm tabular-nums"
            aria-live="polite"
            aria-label="Selected run compared with baseline"
        >
            {#each metrics as item (item.title)}
                <div
                    class="grid grid-cols-[minmax(0,1fr)_auto_auto] items-baseline gap-3 border-b pb-2"
                >
                    <dt class="text-muted-foreground">{item.title}</dt>
                    <dd class="text-right font-medium">
                        <span class="sr-only">Selected </span>{item.value}
                        <span
                            class="block text-xs font-normal text-muted-foreground"
                        >
                            vs {item.base}
                        </span>
                    </dd>
                    <dd class="min-w-16 text-right text-xs font-medium">
                        {item.delta ?? "—"}
                    </dd>
                </div>
            {/each}
        </dl>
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
                    {#if balance}
                        <dl aria-live="polite" class="grid gap-1 tabular-nums">
                            <div class="flex flex-wrap justify-between gap-1">
                                <dt>Price per 1,000 correct</dt>
                                <dd class="font-semibold">
                                    {costLabel(balance.price)}
                                </dd>
                            </div>
                            <div class="flex flex-wrap justify-between gap-1">
                                <dt>Reference price for 50% off</dt>
                                <dd class="font-semibold">
                                    ≥ {costLabel(balance.reference)}
                                </dd>
                            </div>
                        </dl>
                    {:else}
                        <p role="alert">Enter a nonnegative cost.</p>
                    {/if}
                    <p class="text-muted-foreground">
                        Estimate includes warm compute plus the costs you enter.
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
