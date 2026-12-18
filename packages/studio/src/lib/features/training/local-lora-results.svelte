<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { breakdown, type Comparison } from "./local-lora.ts";

    let { result, named = false }: { result: Comparison; named?: boolean } =
        $props();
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
    const groups = $derived(breakdown(rows));
    type Filter = keyof typeof groups;
    const orders = $derived(
        !result.labels ||
            (result.labels.includes("hold") &&
                result.labels.includes("release")),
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
    const percent = (n: number) => ((100 * n) / total).toFixed(1) + "%";
    const summary = $derived(
        `${groups.Fixed.length} fixed · ${groups.Regressions.length} ${groups.Regressions.length === 1 ? "regression" : "regressions"}`,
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
        (value < 1 ? "<1" : Math.round(value)) + " ms";
</script>

<div class="studio-appear @container grid gap-4 border-t pt-5">
    {#if result.previous}
        <div class="flex flex-wrap items-center gap-2">
            <span class="text-xs text-muted-foreground">Compare with</span>
            <div
                role="group"
                aria-label="Compare with"
                class="inline-flex rounded-lg bg-muted p-1"
            >
                {#each ["Previous run", "Base model"] as label, i (label)}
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
                {result.labels
                    ? "Development set · " +
                      total +
                      (total === 1 ? " check" : " checks")
                    : "Same " + total + " orders"} · {summary}
            </p>
        </div>
        <span class="text-sm text-muted-foreground">
            Training took {result.train_seconds.toFixed(1)}s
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
                        {previous
                            ? i
                                ? "Latest run"
                                : "Previous run"
                            : i
                              ? "With LoRA"
                              : "Base"}
                    </h4>
                    {#if previous}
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
                    class="flex flex-wrap justify-between gap-x-3 gap-y-1 text-xs @min-[44rem]:text-sm"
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
                        <dt class="text-muted-foreground">P50</dt>
                        <dd class="font-medium">{ms(score.p50_ms)}</dd>
                    </div>
                    <div>
                        <dt class="text-muted-foreground">P95</dt>
                        <dd class="font-medium">{ms(score.p95_ms)}</dd>
                    </div>
                </dl>
            </div>
        {/each}
    </div>
    <p class="text-xs text-muted-foreground">
        {#if result.labels}
            Both runs use the same {result.labels.length} output labels. Latency covers
            one input at a time after loading.
        {:else}
            Times cover one order at a time after the model loads. An invalid
            answer counts as a miss.
        {/if}
    </p>
    {#if result.unseen}
        <p
            class="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-950 dark:bg-amber-950 dark:text-amber-100"
        >
            {result.unseen} of {total} checks required a label missing from training.
            They count as misses for both models.
        </p>
    {/if}
    {#if orders && groups["False releases"].length}
        <p
            class="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-950 dark:bg-amber-950 dark:text-amber-100"
        >
            LoRA released {groups["False releases"].length === 1
                ? "one order"
                : groups["False releases"].length + " orders"} that should have stayed
            on hold.
        </p>
    {/if}
    <div>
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
                class="max-h-80 divide-y overflow-auto rounded-xl border"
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
                            class="grid grid-cols-3 gap-3 text-xs wrap-anywhere lg:max-w-96 lg:min-w-56"
                        >
                            <div>
                                <dt class="text-muted-foreground">Expected</dt>
                                <dd class="font-medium">{row.expected}</dd>
                            </div>
                            <div>
                                <dt class="text-muted-foreground">
                                    {previous ? "Previous" : "Base"}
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
                                    {previous ? "Latest" : "LoRA"}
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
