<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { breakdown, type Comparison } from "./local-lora.ts";

    let { result }: { result: Comparison } = $props();
    const groups = $derived(breakdown(result.rows));
    type Filter = keyof typeof groups;
    const labels = $derived(Object.keys(groups) as Filter[]);
    let choice = $state<Filter>();
    const selected = $derived(
        choice ?? (groups.Misses.length ? "Misses" : "All"),
    );
    const total = $derived(result.rows.length);
    const scores = $derived([result.base, result.tuned]);
    const percent = (n: number) => ((100 * n) / total).toFixed(1) + "%";
</script>

<div class="grid gap-4 border-t pt-4">
    <div class="flex flex-wrap items-baseline justify-between gap-2">
        <h3 class="text-sm font-medium">
            Same {total} orders · before and after
        </h3>
        <span class="text-xs text-muted-foreground">
            Training took {result.train_seconds.toFixed(1)}s
        </span>
    </div>
    <div class="grid gap-3 sm:grid-cols-2">
        {#each scores as score, i (i)}
            <div class="grid gap-2 rounded-lg border p-3 tabular-nums">
                <div class="flex items-center justify-between gap-2">
                    <span class="text-sm font-medium">
                        {i === 0 ? "Base" : "With LoRA"}
                    </span>
                    <span class="text-xs text-muted-foreground">
                        {score.correct} of {total} correct
                    </span>
                </div>
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <strong class="text-2xl font-semibold tracking-tight">
                        {percent(score.correct)}
                    </strong>
                    <span class="text-xs">
                        {score.false_releases} false {score.false_releases === 1
                            ? "release"
                            : "releases"}
                    </span>
                </div>
                <div class="h-1.5 overflow-hidden rounded-full bg-muted">
                    <div
                        class={i === 0
                            ? "h-full bg-muted-foreground"
                            : "h-full bg-primary"}
                        style:width={percent(score.correct)}
                    ></div>
                </div>
                <p class="text-xs text-muted-foreground">
                    p50 {Math.round(score.p50_ms)} ms · p95 {Math.round(
                        score.p95_ms,
                    )} ms
                </p>
            </div>
        {/each}
    </div>
    <p class="text-xs text-muted-foreground">
        Both models chose hold or release. Latency covers one order at a time on
        the loaded model.
    </p>
    {#if groups["False releases"].length}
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
            aria-label="Review orders"
            class="mb-2 flex flex-wrap gap-1"
        >
            {#each labels as label (label)}
                <Button
                    size="sm"
                    variant={selected === label ? "secondary" : "ghost"}
                    aria-pressed={selected === label}
                    onclick={() => (choice = label)}
                >
                    {label} · {groups[label].length}
                </Button>
            {/each}
        </div>
        <ul
            class="max-h-80 divide-y overflow-auto rounded-lg border"
            aria-label="Order results"
        >
            {#each groups[selected] as row (row.order)}
                <li
                    class="grid items-center gap-2 p-3 text-sm lg:grid-cols-[minmax(0,1fr)_auto] lg:gap-6"
                >
                    <span>
                        {row.order.replace(/ Reply hold or release\.$/, "")}
                    </span>
                    <dl class="grid grid-cols-3 gap-3 text-xs lg:min-w-56">
                        <div>
                            <dt class="text-muted-foreground">Expected</dt>
                            <dd class="font-medium">{row.expected}</dd>
                        </div>
                        <div>
                            <dt class="text-muted-foreground">Base</dt>
                            <dd>{row.base}</dd>
                        </div>
                        <div>
                            <dt class="text-muted-foreground">LoRA</dt>
                            <dd
                                class={row.tuned !== row.expected
                                    ? "font-medium text-destructive"
                                    : "font-medium"}
                            >
                                {row.tuned}
                            </dd>
                        </div>
                    </dl>
                </li>
            {:else}
                <li class="p-3 text-sm text-muted-foreground">
                    No orders in this group.
                </li>
            {/each}
        </ul>
    </div>
</div>
