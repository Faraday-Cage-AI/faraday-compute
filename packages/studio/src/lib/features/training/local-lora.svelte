<script lang="ts">
    import { onMount } from "svelte";
    import RefreshIcon from "@lucide/svelte/icons/refresh-cw";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Progress } from "#lib/components/ui/progress/index.js";
    import { ApiError } from "#lib/api/errors.ts";
    import { useStudio } from "#lib/state/context.ts";
    import LabelNames from "./local-label-names.svelte";
    import LabelCoverage from "./local-labels.svelte";
    import Evaluation from "./local-evaluation.svelte";
    import Prediction from "./local-prediction.svelte";
    import Results from "./local-lora-results.svelte";
    import {
        trialProgress,
        labelWarning,
        sameLabels,
        type LabelName,
        type Trial,
    } from "./local-lora.ts";

    const studio = useStudio();
    // The parent keys each instance to a single dataset.
    let {
        dataset,
        dev,
        disabled = false,
    }: { dataset?: string; dev?: string; disabled?: boolean } = $props();
    const route = $derived(
        dataset ? "/v1/local-lora/datasets/" + dataset : "/v1/local-lora",
    );
    let trial = $state<Trial>();
    let writing = $state(false);
    let predicting = $state(false);
    let scoring = $state(false);
    let downloading = $state(false);
    let issue = $state("");
    let expanded = $state(false);
    let draft = $state<LabelName[] | null>();
    const warning = $derived(labelWarning(draft));
    const attempt = $derived(trial?.attempt);
    const running = $derived(attempt?.status === "running");
    const notice = $derived(
        attempt &&
            {
                failed: "The local run failed. Check the MLX installation and cached weights.",
                timed_out: "The local run reached its time limit.",
                interrupted:
                    "The operator restarted before the result was verified.",
                stopped: "Training stopped.",
                running: "",
                completed: "",
            }[attempt.status],
    );
    let alive = false;
    let version = 0;
    const timers = studio.env.timers;
    let timer: ReturnType<typeof timers.setTimeout> | undefined;
    onMount(() => {
        alive = true;
        void update();
        return () => {
            alive = false;
            timers.clearTimeout(timer);
        };
    });

    async function update(action: "start" | "stop" | "read" = "read") {
        if (writing || !alive || !studio.connected) return;
        if (
            action === "start" &&
            (!trial?.ready ||
                running ||
                issue ||
                disabled ||
                predicting ||
                scoring ||
                warning)
        )
            return;
        if (action === "stop" && !running) return;
        const source = dataset;
        const current = ++version;
        const epoch = studio.epoch;
        const valid = () =>
            alive &&
            epoch === studio.epoch &&
            current === version &&
            source === dataset;
        writing = action !== "read";
        timers.clearTimeout(timer);
        issue = "";
        try {
            const names =
                draft === undefined
                    ? trial?.label_names
                    : draft?.map((pair) => ({
                          ...pair,
                          name: pair.name.trim(),
                      }));
            let pin = trial?.recipe_sha256;
            if (
                action === "start" &&
                trial &&
                !sameLabels(trial.label_names, names)
            ) {
                const preview = await studio.post<Trial>(route + "/preview", {
                    label_names: names ?? null,
                });
                if (!valid() || disabled || !studio.connected) return;
                if (
                    !preview.ready ||
                    !preview.can_predict ||
                    preview.recipe.dataset_id !== source ||
                    preview.recipe.audit_sha256 !== trial.recipe.audit_sha256 ||
                    preview.attempt?.run_id !== attempt?.run_id ||
                    !!preview.recipe.label_names_sha256 !== !!names ||
                    !sameLabels(preview.label_names, names)
                ) {
                    issue =
                        "The label preview changed. Refresh before training.";
                    return;
                }
                pin = preview.recipe_sha256;
            }
            const next =
                action === "read"
                    ? await studio.api<Trial>(route)
                    : action === "stop"
                      ? await studio.post<Trial>(
                            route + "/" + attempt?.run_id + "/stop",
                            {},
                        )
                      : await studio.post<Trial>(route, {
                            recipe_sha256: pin,
                            ...(names ? { label_names: names } : {}),
                            previous_id: attempt?.run_id ?? null,
                            run_id: crypto.randomUUID(),
                            approved: true,
                        });
            if (!valid()) return;
            if (
                source &&
                (next.recipe.dataset_id !== source ||
                    next.recipe.split !== "dev" ||
                    !!next.recipe.label_names_sha256 !== !!next.label_names ||
                    (dev && next.recipe.audit_sha256 !== dev) ||
                    !next.recipe.test_reserved ||
                    !next.recipe.label_count ||
                    (next.result &&
                        (next.result.rows.length !== next.recipe.cases ||
                            next.result.labels?.length !==
                                next.recipe.label_count)))
            ) {
                trial = undefined;
                issue =
                    "Dataset changed. Reopen the saved dataset before training.";
                return;
            }
            if (
                next.attempt?.status === "completed" &&
                (running || action === "start")
            )
                expanded = true;
            if (action === "start" || next.attempt?.run_id !== attempt?.run_id)
                draft = undefined;
            trial = next;
            if (next.attempt?.status === "running")
                timer = timers.setTimeout(() => void update(), 1000);
        } catch (error) {
            if (valid()) {
                if (source) trial = undefined;
                issue =
                    source && error instanceof ApiError && error.status === 409
                        ? error.message
                        : "Couldn’t confirm the run. Refresh before trying again.";
            }
        } finally {
            if (valid()) writing = false;
        }
    }

    async function adapter(id: string) {
        if (downloading) return;
        const epoch = studio.epoch;
        downloading = true;
        try {
            const bytes = await studio.api<Blob>(
                route + "/" + id + "/adapter",
                { blob: true },
            );
            if (alive && epoch === studio.epoch && trial?.result_id === id)
                studio.saveBlob(bytes, "qwen3-" + id + ".safetensors");
        } catch {
            if (alive && epoch === studio.epoch)
                studio.notify(
                    "Couldn’t verify this adapter. Refresh the run.",
                    true,
                );
        } finally {
            downloading = false;
        }
    }
</script>

<svelte:window
    onfocus={() => {
        if (!running && !writing) void update();
    }}
/>
<section
    aria-label="Local LoRA"
    class="studio-appear flex min-w-0 flex-col gap-4 rounded-2xl border bg-card p-4 text-card-foreground shadow-xs sm:p-6"
>
    <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="grid gap-1.5">
            <div class="flex flex-wrap items-center gap-2">
                <h2 class="text-xl font-semibold tracking-tight">
                    Qwen3-4B · LoRA
                </h2>
                <Badge variant="secondary">Local GPU</Badge>
            </div>
            {#if trial}
                <p class="text-sm text-muted-foreground">
                    {#if dataset}
                        {trial.recipe.train} training rows · {trial.recipe
                            .cases} development checks · {trial.recipe
                            .test_reserved} saved for final testing
                    {:else}
                        Train on {trial.recipe.train} synthetic orders. Compare both
                        models on {trial.recipe.cases} others.
                    {/if}
                </p>
            {/if}
        </div>
        <div class="flex flex-wrap gap-2">
            {#if issue || (!trial?.ready && trial)}
                <Button size="sm" variant="outline" onclick={() => update()}>
                    Refresh run
                </Button>
            {:else if !running && trial}
                <Button
                    aria-label="Refresh local trial"
                    title="Refresh local trial"
                    size="icon"
                    variant="ghost"
                    disabled={writing}
                    onclick={() => update()}
                >
                    <RefreshIcon />
                </Button>
            {/if}
            {#if running && studio.workspace?.workspace_role !== "viewer"}
                <Button
                    size="sm"
                    variant="outline"
                    disabled={writing}
                    onclick={() => update("stop")}
                >
                    Stop run
                </Button>
            {:else if trial?.ready && !issue && studio.workspace?.workspace_role !== "viewer"}
                <Button
                    size="sm"
                    class="h-10 rounded-full px-4"
                    variant={trial.result ? "outline" : "default"}
                    disabled={writing ||
                        downloading ||
                        disabled ||
                        predicting ||
                        scoring ||
                        !!warning}
                    onclick={() => update("start")}
                >
                    {writing
                        ? "Starting…"
                        : trial.result
                          ? "Train again"
                          : "Train and compare"}
                </Button>
            {/if}
        </div>
    </div>

    {#if issue}
        <p role="alert" class="text-sm text-destructive">{issue}</p>
    {:else if !trial}
        <p role="status" class="text-sm text-muted-foreground">
            Checking the local GPU…
        </p>
    {:else if running && attempt}
        {@const progress = trialProgress(trial)}
        <div class="grid gap-2">
            <p class="flex justify-between gap-2 text-sm tabular-nums">
                <span>{progress.caption}</span><span>
                    {Math.floor(attempt.seconds)}s
                </span>
            </p>
            <Progress
                aria-label="Training and evaluation"
                value={progress.value}
            />
        </div>
    {:else if !trial.ready}
        <p class="text-sm text-muted-foreground">
            Check the operator’s MLX environment and cached Qwen3-4B weights.
        </p>
    {:else if notice}
        <p role="status" class="text-sm">{notice}</p>
    {/if}

    {#if trial}
        {#if dataset && trial.coverage}
            {#if trial.can_predict && trial.ready && !running && studio.workspace?.workspace_role !== "viewer"}
                {#key attempt?.run_id}
                    <LabelNames
                        {trial}
                        bind:draft
                        {warning}
                        disabled={writing || disabled || predicting || scoring}
                    />
                {/key}
            {/if}
            <LabelCoverage
                coverage={trial.coverage}
                result={running ? null : trial.result}
                label_names={trial.label_names}
            />
        {/if}
        {#if dataset && trial.recipe.evidence_kind === "customer" && !running}
            <p class="text-xs text-muted-foreground">
                The adapter stays on this Mac. Exported reports include
                development inputs and answers.
            </p>
        {/if}
        <details class="text-xs text-muted-foreground">
            <summary class="cursor-pointer py-1">
                <span class="font-medium text-foreground">
                    View training examples
                </span>
                {#if dataset}
                    · {trial.recipe.label_count} labels{/if} · Apple GPU · No provider
                charges
            </summary>
            <div class="mt-3 grid gap-2 rounded-lg bg-muted/50 p-3">
                {#each trial.sample as [prompt, label] (prompt)}
                    <p
                        class="flex flex-wrap justify-between gap-3 wrap-anywhere"
                    >
                        <span>{prompt}</span><strong class="text-foreground">
                            {label}
                        </strong>
                    </p>
                {/each}
                <p>
                    Rank {trial.recipe.rank} · {trial.recipe.epochs} epochs · {trial
                        .recipe.steps} steps · {trial.recipe.max_seconds / 60} minute
                    limit
                </p>
            </div>
        </details>
        {#if trial.result && trial.result_id && !running}
            {@const result = trial.result}
            {@const id = trial.result_id}
            <div
                class="flex flex-wrap items-center justify-between gap-2 border-t pt-3"
            >
                <Button
                    size="sm"
                    variant="secondary"
                    class="rounded-full px-4"
                    aria-expanded={expanded}
                    onclick={() => (expanded = !expanded)}
                >
                    {expanded ? "Hide results" : "Review results"} · {result
                        .tuned.correct}/{result.rows.length} correct
                </Button>
                <div class="flex flex-wrap gap-1">
                    <Button
                        size="sm"
                        variant="ghost"
                        onclick={() =>
                            studio.saveJson(
                                {
                                    run_id: id,
                                    recipe: trial?.recipe,
                                    recipe_sha256: trial?.recipe_sha256,
                                    coverage: trial?.coverage,
                                    label_names: trial?.label_names,
                                    ...result,
                                },
                                "qwen3-" + id + ".json",
                            )}
                    >
                        Save report
                    </Button>
                    <Button
                        size="sm"
                        variant="outline"
                        disabled={downloading || writing}
                        onclick={() => adapter(id)}
                    >
                        Download adapter
                    </Button>
                </div>
            </div>
            <p class="text-xs text-muted-foreground">
                {#if attempt?.run_id === id}Completed in {attempt.seconds.toFixed(
                        1,
                    )}s.{:else}Last completed run.{/if}
                {dataset
                    ? "A successful run replaces this adapter. Studio keeps the previous scores for comparison."
                    : "Save both files before the next successful run replaces them."}
            </p>
            {#if dataset && trial.can_predict && !running && trial.ready && !issue}
                {#key id}
                    <Prediction
                        {dataset}
                        run={id}
                        adapter={result.adapter_sha256}
                        labelNames={trial.label_names}
                        disabled={disabled || writing || scoring}
                        bind:pending={predicting}
                    />
                    {#if result.labels}
                        <Evaluation
                            run={{
                                dataset,
                                run: id,
                                adapter: result.adapter_sha256,
                                labels: result.labels,
                                names: trial.label_names,
                            }}
                            disabled={disabled || writing || predicting}
                            bind:pending={scoring}
                        />
                    {/if}
                {/key}
            {/if}
            {#if expanded}
                {#key id}<Results
                        {result}
                        names={trial.label_names}
                        named={!!trial.label_names}
                    />{/key}
            {/if}
        {/if}
    {/if}
</section>
