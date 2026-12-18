<script lang="ts">
    import { tick } from "svelte";
    import type { EvaluationComparison } from "./local-evaluation.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import {
        breakdown,
        isRelease,
        type Comparison,
        type LabelName,
    } from "./local-lora.ts";

    let {
        result,
        named = false,
        paired = false,
        names,
    }: {
        result: Comparison | EvaluationComparison;
        named?: boolean;
        paired?: boolean;
        names?: LabelName[];
    } = $props();
    const fresh = $derived("evaluation_seconds" in result);
    const referenceName = $derived(
        paired ? "Earlier model" : fresh ? "Saved scores" : "Previous run",
    );
    let compareBase = $state(false);
    const previous = $derived(compareBase ? undefined : result.previous);
    const first = $derived(previous?.tuned ?? result.base);
    const rows = $derived(
        previous
            ? result.rows.map((row) => ({
                  ...row,
                  base: row.previous ?? null,
                  base_ms: row.previous_ms ?? 0,
              }))
            : result.rows,
    );
    const all = $derived(breakdown(rows));
    const visibleLabels = $derived(
        result.labels?.filter((label) =>
            rows.some((row) => row.expected === label),
        ) ?? [],
    );
    const display = (label: string) => {
        const name = names?.find((item) => item.label === label)?.name;
        return name ? label + " · " + name : label;
    };
    let filter = $state("");
    const groups = $derived(
        filter ? breakdown(rows.filter((row) => row.expected === filter)) : all,
    );
    type Filter = keyof typeof groups;
    const orders = $derived(
        !result.labels ||
            (result.labels.includes("hold") && result.labels.some(isRelease)),
    );
    const labels = $derived(
        (Object.keys(groups) as Filter[]).filter(
            (name) => orders || name !== "False releases",
        ),
    );
    let choice = $state<Filter>();
    const selected = $derived(
        choice ??
            (groups.Misses.length
                ? "Misses"
                : groups.Changed.length
                  ? "Changed"
                  : "All"),
    );
    const total = $derived(result.rows.length);
    const scores = $derived([first, result.tuned]);
    // A label filter must never turn a varied set of predictions into a warning.
    const required = $derived(new Set(rows.map((row) => row.expected)).size);
    const warnings = $derived(
        (["base", "tuned"] as const).map((side) => {
            if (total < 2) return "";
            const label = rows[0][side];
            if (!rows.every((row) => row[side] === label)) return "";
            if (label === null) return `No valid answers in ${total} cases.`;
            return required > 1
                ? `All ${total} answers were “${label}”. These cases need ${required} labels.`
                : "";
        }),
    );
    let decisions = $state<HTMLUListElement>();
    async function reviewMisses() {
        filter = "";
        choice = "Misses";
        await tick();
        if (!decisions) return;
        decisions.scrollTop = 0;
        decisions.focus();
        decisions.scrollIntoView({ block: "nearest" });
    }
    const percent = (n: number) => ((100 * n) / total).toFixed(1) + "%";
    const summary = $derived(
        `${all.Fixed.length} fixed · ${all.Regressions.length} ${all.Regressions.length === 1 ? "regression" : "regressions"}`,
    );
    const gain = $derived(result.tuned.correct - first.correct);
    const change = $derived(
        gain === 0
            ? "Same accuracy"
            : Math.abs(gain) +
                  (gain > 0 ? " more" : " fewer") +
                  (Math.abs(gain) === 1
                      ? " correct answer"
                      : " correct answers"),
    );
    const ms = (value: number) =>
        value >= 1000
            ? (value / 1000).toFixed(2) + " s"
            : (value < 1 ? "<1" : Math.round(value)) + " ms";
</script>

<div
    class="studio-appear @container grid min-w-0 grid-cols-1 gap-4 border-t pt-5"
>
    {#if result.previous}
        <div class="flex flex-wrap items-center gap-2">
            <span class="text-xs text-muted-foreground">Compare with</span>
            <div
                role="group"
                aria-label="Compare with"
                class="inline-flex flex-wrap rounded-lg bg-muted p-1"
            >
                {#each [referenceName, "Base model"] as label, i (label)}
                    <Button
                        size="sm"
                        class="h-7 px-2 text-xs"
                        variant={compareBase === !!i ? "outline" : "ghost"}
                        aria-pressed={compareBase === !!i}
                        onclick={() => {
                            compareBase = !!i;
                            choice = undefined;
                        }}
                    >
                        {label}
                    </Button>
                {/each}
            </div>
        </div>
    {/if}
    <div class="flex flex-wrap items-baseline justify-between gap-2">
        <div>
            <h3 class="text-2xl font-semibold tracking-tight">{change}</h3>
            <p class="mt-1 text-sm text-muted-foreground">
                {fresh
                    ? total + (total === 1 ? " new case" : " new cases")
                    : result.labels
                      ? "Development set · " +
                        total +
                        (total === 1 ? " check" : " checks")
                      : "Same " + total + " orders"} · {summary}
            </p>
        </div>
        <span class="text-sm text-muted-foreground">
            {#if "evaluation_seconds" in result}
                {result.evaluation_seconds.toFixed(1)}s total · {ms(
                    (1000 * result.evaluation_seconds) / total,
                )} per case
            {:else}
                Training took {result.train_seconds.toFixed(1)}s
            {/if}
        </span>
    </div>
    <div
        class="divide-y rounded-xl bg-muted/65 px-4 tabular-nums @min-[44rem]:px-6"
    >
        {#each scores as score, i (i)}
            <div
                class="grid gap-x-6 gap-y-2 py-4 @min-[44rem]:grid-cols-[6rem_1fr_17rem] @min-[44rem]:items-center"
            >
                <div>
                    <h4 class="font-medium">
                        {paired && i
                            ? "New model"
                            : previous
                              ? i
                                  ? "Latest run"
                                  : referenceName
                              : i
                                ? "With LoRA"
                                : "Base"}
                    </h4>
                    {#if previous && "named" in previous}
                        <p class="text-xs text-muted-foreground">
                            {(i ? named : previous.named)
                                ? "Label names"
                                : "Original labels"}
                        </p>
                    {/if}
                </div>
                <div class="grid gap-2">
                    <div
                        class="flex flex-wrap items-baseline justify-between gap-2"
                    >
                        <span class="text-xl font-semibold tracking-tight">
                            {percent(score.correct)}
                        </span>
                        <span class="text-sm">
                            {score.correct} of {total} correct
                        </span>
                    </div>
                    <div
                        class="h-2 overflow-hidden rounded-full bg-border"
                        aria-hidden="true"
                    >
                        <div
                            class={i === 0
                                ? "h-full rounded-full bg-muted-foreground"
                                : "h-full rounded-full bg-primary"}
                            style:width={percent(score.correct)}
                        ></div>
                    </div>
                </div>
                <dl
                    class="grid grid-cols-3 gap-x-1.5 gap-y-1 text-xs wrap-anywhere @min-[16rem]:flex @min-[16rem]:flex-wrap @min-[16rem]:justify-between @min-[16rem]:gap-x-3 @min-[44rem]:text-sm"
                >
                    <div>
                        <dt class="text-muted-foreground">
                            {orders ? "False releases" : "Misses"}
                        </dt>
                        <dd class="font-medium">
                            {orders
                                ? score.false_releases
                                : total - score.correct}
                        </dd>
                    </div>
                    <div>
                        <dt class="text-muted-foreground">
                            P50{fresh ? " finish" : ""}
                        </dt>
                        <dd class="font-medium">{ms(score.p50_ms)}</dd>
                    </div>
                    <div>
                        <dt class="text-muted-foreground">
                            P95{fresh ? " finish" : ""}
                        </dt>
                        <dd class="font-medium">{ms(score.p95_ms)}</dd>
                    </div>
                </dl>
                {#if warnings[i]}
                    <div
                        role="note"
                        class="flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-950 @min-[44rem]:col-span-3 dark:bg-amber-950 dark:text-amber-100"
                    >
                        <span class="wrap-anywhere">{warnings[i]}</span>
                        {#if i && all.Misses.length}
                            <button
                                class="cursor-pointer font-medium underline underline-offset-4"
                                onclick={reviewMisses}
                            >
                                Review misses
                            </button>
                        {/if}
                    </div>
                {/if}
            </div>
        {/each}
    </div>
    <p class="text-xs text-muted-foreground">
        {#if fresh}
            {#if paired}
                Total includes startup, the base check and both adapters.
            {:else}
                Total includes startup, the base check and this adapter.
            {/if}
            P50 and P95 measure time from the start of each pass until 50% and 95%
            of answers finish.
        {:else if result.labels}
            Both runs use the same {result.labels.length} output labels. Latency covers
            one input at a time after loading.
        {:else}
            Times cover one order at a time after the model loads. An invalid
            answer counts as a miss.
        {/if}
    </p>
    {#if fresh && result.labels}
        <details class="rounded-lg border text-xs">
            <summary class="cursor-pointer px-3 py-2 font-medium">
                Accuracy by label
            </summary>
            <table class="w-full text-right tabular-nums">
                <thead>
                    <tr class="[&>*]:p-2">
                        <th class="text-left">Expected</th><th>
                            {previous ? (paired ? "Earlier" : "Saved") : "Base"}
                        </th><th>{paired ? "New" : "LoRA"}</th>
                    </tr>
                </thead>
                <tbody>
                    {#each result.labels as label (label)}
                        {@const group = rows.filter(
                            (row) => row.expected === label,
                        )}
                        {#if group.length}
                            <tr class="border-t [&>*]:p-2">
                                <th
                                    class="text-left font-mono font-normal wrap-anywhere"
                                >
                                    {display(label)}
                                </th>
                                <td>
                                    {group.filter((row) => row.base === label)
                                        .length}/{group.length}
                                </td>
                                <td>
                                    {group.filter((row) => row.tuned === label)
                                        .length}/{group.length}
                                </td>
                            </tr>
                        {/if}
                    {/each}
                </tbody>
            </table>
        </details>
    {/if}
    {#if result.unseen}
        <p
            class="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-950 dark:bg-amber-950 dark:text-amber-100"
        >
            {result.unseen} of {total} checks required a label missing from training.
            They count as misses for both models.
        </p>
    {/if}
    {#each [result.review_qa, previous?.review_qa] as rowsToCheck, side (side)}
        {#if rowsToCheck?.length}
            <p role="status" class="rounded-lg border bg-muted p-3 text-sm">
                <strong>
                    {side ? referenceName : previous ? "New model" : "LoRA"} · Review
                    {rowsToCheck.length}
                    {rowsToCheck.length === 1 ? "order" : "orders"}
                </strong>
                <br />
                QA grades in {rowsToCheck.length === 1 ? "row" : "rows"}
                {rowsToCheck.slice(0, 6).join(", ")}{rowsToCheck.length > 6
                    ? " and " + (rowsToCheck.length - 6) + " more"
                    : ""}
                were missing from training. All rows count toward the score.
            </p>
        {/if}
    {/each}
    {#if orders && all["False releases"].length}
        <p
            class="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-950 dark:bg-amber-950 dark:text-amber-100"
        >
            LoRA released {all["False releases"].length === 1
                ? "one order"
                : all["False releases"].length + " orders"} that should have stayed
            on hold.
        </p>
    {/if}
    <div>
        {#if visibleLabels.length > 1}
            <label
                class="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground"
            >
                Filter decisions
                <select
                    class="max-w-full rounded-md border bg-background px-2 py-1 text-foreground"
                    bind:value={filter}
                    onchange={() => (choice = undefined)}
                >
                    <option value="">All labels</option>
                    {#each visibleLabels as label (label)}
                        <option value={label}>{display(label)}</option>
                    {/each}
                </select>
            </label>
        {/if}
        <div
            role="group"
            aria-label={result.labels ? "Review decisions" : "Review orders"}
            class="mb-2 flex flex-wrap gap-1"
        >
            {#each labels as label (label)}
                <Button
                    size="sm"
                    class="rounded-full px-3"
                    variant={selected === label ? "secondary" : "ghost"}
                    aria-pressed={selected === label}
                    onclick={() => (choice = label)}
                >
                    {label} · {groups[label].length}
                </Button>
            {/each}
        </div>
        {#key selected}
            <ul
                bind:this={decisions}
                tabindex="-1"
                class="max-h-80 scroll-mt-4 divide-y overflow-auto rounded-xl border"
                aria-label={result.labels
                    ? "Development results"
                    : "Order results"}
            >
                {#each groups[selected] as row (row.order)}
                    <li
                        class="grid items-center gap-2 p-3 text-sm lg:grid-cols-[minmax(0,1fr)_auto] lg:gap-6"
                    >
                        <span class="wrap-anywhere whitespace-pre-wrap">
                            {result.labels
                                ? row.order
                                : row.order.replace(
                                      / Reply hold or release\.$/,
                                      "",
                                  )}
                        </span>
                        <dl
                            class="grid gap-1 text-xs wrap-anywhere lg:max-w-96 lg:min-w-56 @min-[16rem]:grid-cols-3 @min-[16rem]:gap-3 @max-[16rem]:[&>div]:flex @max-[16rem]:[&>div]:justify-between @max-[16rem]:[&>div]:gap-2"
                        >
                            <div>
                                <dt class="text-muted-foreground">Expected</dt>
                                <dd class="font-medium">{row.expected}</dd>
                            </div>
                            <div>
                                <dt class="text-muted-foreground">
                                    {previous
                                        ? paired
                                            ? "Earlier"
                                            : fresh
                                              ? "Saved"
                                              : "Previous"
                                        : "Base"}
                                </dt>
                                <dd
                                    class={row.base !== row.expected
                                        ? "font-medium text-destructive"
                                        : "font-medium"}
                                >
                                    {row.base ?? "Invalid"}
                                </dd>
                            </div>
                            <div>
                                <dt class="text-muted-foreground">
                                    {paired
                                        ? "New"
                                        : previous
                                          ? "Latest"
                                          : "LoRA"}
                                </dt>
                                <dd
                                    class={row.tuned !== row.expected
                                        ? "font-medium text-destructive"
                                        : "font-medium"}
                                >
                                    {row.tuned ?? "Invalid"}
                                </dd>
                            </div>
                        </dl>
                    </li>
                {:else}
                    <li class="p-3 text-sm text-muted-foreground">
                        No matches in this group.
                    </li>
                {/each}
            </ul>
        {/key}
    </div>
</div>
