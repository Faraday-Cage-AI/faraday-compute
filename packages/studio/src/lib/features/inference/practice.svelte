<script lang="ts">
    import { onDestroy } from "svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import {
        requestExamples,
        orderPracticeCount,
        practiceTasks,
        type PracticeTask,
        type PracticeSet,
    } from "#lib/features/data/synthetic.ts";

    let {
        tasks,
        sample = false,
        open,
    }: {
        tasks: Partial<Record<PracticeTask, number>>;
        sample?: boolean;
        open: (item: PracticeSet | "custom") => void;
    } = $props();
    const studio = useStudio();
    const options = $derived(
        (Object.keys(practiceTasks) as PracticeTask[])
            .filter((k) => sample || (tasks[k] ?? 0) > 0)
            .sort((a, b) => (tasks[b] ?? 0) - (tasks[a] ?? 0)),
    );
    let selected = $state<PracticeTask | "custom" | "">("");
    const choice = $derived(
        selected === "custom" || (selected && options.includes(selected))
            ? selected
            : sample
              ? "custom"
              : (options[0] ?? "custom"),
    );
    const count = $derived(
        choice === "order_release" ? orderPracticeCount : 60,
    );
    let loading = $state(false);
    let error = $state(false);
    let disposed = false;
    onDestroy(() => {
        disposed = true;
    });
    async function preview() {
        const task = choice;
        if (loading || !studio.connected) return;
        if (task === "custom") return open("custom");
        const epoch = studio.epoch,
            view = studio.viewGeneration;
        loading = true;
        error = false;
        try {
            const recipe = {
                task,
                seed: crypto.getRandomValues(new Uint32Array(1))[0] >>> 1,
                count,
            };
            const data = await requestExamples(studio, recipe);
            if (
                !disposed &&
                studio.connected &&
                epoch === studio.epoch &&
                view === studio.viewGeneration &&
                task === choice
            )
                open({ recipe, data });
        } catch {
            if (!disposed) error = true;
        } finally {
            loading = false;
        }
    }
</script>

<div
    class={sample
        ? "flex flex-wrap items-center gap-3 rounded-lg border bg-card p-4"
        : "flex flex-wrap items-center gap-3 border-t px-4 py-3"}
>
    <div class="mr-auto min-w-0 grow basis-52">
        <h3 class="font-medium">
            {sample ? "Generate synthetic data" : "Practice similar tasks"}
        </h3>
        <p class="text-xs text-muted-foreground">
            {choice === "custom"
                ? "Set a rule for new synthetic examples."
                : choice === "order_release"
                  ? "Try four versions of each order. Only stock and QA change. No original orders are copied."
                  : sample
                    ? "Review synthetic examples, train on the workspace CPU and check the results."
                    : "Suggested from reviewed mistakes. Only the task type carries over."}
        </p>
    </div>
    {#if options.length}
        <select
            aria-label="Practice task"
            class="h-8 max-w-full min-w-0 rounded-md border bg-background px-2 text-sm"
            value={choice}
            disabled={loading}
            onchange={(e) => {
                selected = e.currentTarget.value as PracticeTask | "custom";
                error = false;
            }}
        >
            {#if sample}<option value="custom">Custom rule</option>{/if}
            <optgroup
                label={sample ? "Example templates" : "From reviewed mistakes"}
            >
                {#each options as key (key)}
                    <option value={key}>
                        {practiceTasks[key]}{#if !sample}
                            · {tasks[key]}
                            {tasks[key] === 1 ? "error" : "errors"}{/if}
                    </option>
                {/each}
            </optgroup>
            {#if !sample}<option value="custom">Other numeric task</option>{/if}
        </select>
    {/if}
    <Button size="sm" onclick={preview} disabled={loading}>
        {loading
            ? "Generating…"
            : choice === "custom"
              ? "Generate data"
              : "Preview " + count + " examples"}
    </Button>
    {#if error}<p role="alert" class="basis-full text-sm text-destructive">
            Couldn’t verify the new examples. Try again.
        </p>{/if}
</div>
