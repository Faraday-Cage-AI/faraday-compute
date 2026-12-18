<script lang="ts">
    import { onMount } from "svelte";
    import RefreshIcon from "@lucide/svelte/icons/refresh-cw";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Progress } from "#lib/components/ui/progress/index.js";
    import { ApiError } from "#lib/api/errors.ts";
    import { useStudio } from "#lib/state/context.ts";
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import ModelReview from "./local-choice.svelte";
    import { modelChoice } from "./local-choice.ts";
    import LabelNames from "./local-label-names.svelte";
    import LabelCoverage from "./local-labels.svelte";
    import Evaluation from "./local-evaluation.svelte";
    import Additions from "./local-additions.svelte";
    import {
        trainingDigest,
        overlap,
        type TrainingExample,
        type Checkpoint,
    } from "./local-additions.ts";
    import Prediction from "./local-prediction.svelte";
    import Results from "./local-lora-results.svelte";
    import {
        trialProgress,
        validReview,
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
    let switching = $state(false);
    let replacePin = $state("");
    const choice = $derived(modelChoice(trial));
    const protect = $derived(!!choice && replacePin !== trial?.review?.sha256);
    let additions: ReturnType<typeof Additions> | undefined = $state();
    let rows = $state<TrainingExample[]>([]);
    let reviewed = $state(false);
    let editing = $state(false);
    let extraIssue = $state("");
    let recent = $state<Checkpoint>();
    const original = $derived(
        (trial?.recipe.train ?? 0) - (trial?.recipe.added_examples?.count ?? 0),
    );
    const limit = $derived(Math.min(64, 300 - original));
    const active = $derived(
        recent?.epoch === studio.epoch && recent.receipt.dataset_id === dataset
            ? recent
            : undefined,
    );
    const requiresReview = $derived(
        protect ||
            editing ||
            !!(rows.length && (!reviewed || overlap(rows, active?.cases))),
    );
    let predicting = $state(false);
    let scoring = $state(false);
    let downloading = $state(false);
    const busy = $derived(
        writing || disabled || downloading || predicting || scoring,
    );
    let issue = $state("");
    let expanded = $state(false);
    let draft = $state<LabelName[] | null>();
    let balance = $state<boolean>();
    const calculate = $derived(
        !!trial?.can_calculate_balance &&
            (balance ?? trial.recipe.order_balance === "v1"),
    );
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

    async function update(
        action: "start" | "stop" | "read" | "select" = "read",
    ) {
        if (writing || !alive || !studio.connected) return;
        if (
            action === "start" &&
            (!trial?.ready ||
                running ||
                issue ||
                disabled ||
                predicting ||
                scoring ||
                downloading ||
                requiresReview ||
                warning)
        )
            return;
        if (action === "stop" && !running) return;
        const comparison = choice;
        const review = trial?.review;
        if (
            action === "select" &&
            (!comparison ||
                !review ||
                running ||
                busy ||
                issue ||
                studio.workspace?.workspace_role === "viewer")
        )
            return;
        const source = dataset;
        const current = ++version;
        const epoch = studio.epoch;
        const valid = () =>
            alive &&
            epoch === studio.epoch &&
            current === version &&
            source === dataset;
        switching = action === "select";
        writing = action !== "read";
        timers.clearTimeout(timer);
        issue = "";
        let previewing = false;
        try {
            const names =
                draft === undefined
                    ? trial?.label_names
                    : draft?.map((pair) => ({
                          ...pair,
                          name: pair.name.trim(),
                      }));
            let pin = trial?.recipe_sha256;
            const order = calculate ? { order_balance: true } : {};
            const examples = rows.length
                ? rows.map((r) => ({ ...r }))
                : undefined;
            if (
                action === "start" &&
                trial &&
                (examples ||
                    calculate !== !!trial.recipe.order_balance ||
                    trial.recipe.added_examples ||
                    !sameLabels(trial.label_names, names))
            ) {
                previewing = true;
                extraIssue = "";
                const hash = examples
                    ? await trainingDigest(examples, names)
                    : undefined;
                if (!valid() || disabled || !studio.connected || requiresReview)
                    return;
                const preview = await studio.post<Trial>(route + "/preview", {
                    label_names: names ?? null,
                    ...order,
                    ...(examples ? { examples } : {}),
                });
                if (!valid() || disabled || !studio.connected || requiresReview)
                    return;
                if (
                    preview.review?.sha256 !== review?.sha256 ||
                    !preview.ready ||
                    !preview.can_predict ||
                    preview.recipe.order_balance !==
                        (calculate ? "v1" : undefined) ||
                    preview.recipe.dataset_id !== source ||
                    preview.recipe.audit_sha256 !== trial.recipe.audit_sha256 ||
                    preview.attempt?.run_id !== attempt?.run_id ||
                    !!preview.recipe.label_names_sha256 !== !!names ||
                    !sameLabels(preview.label_names, names) ||
                    preview.recipe.added_examples?.count !== examples?.length ||
                    preview.recipe.added_examples?.examples_sha256 !== hash ||
                    preview.recipe.train !==
                        original + (examples?.length ?? 0) ||
                    preview.recipe.cases !== trial.recipe.cases ||
                    preview.recipe.test_reserved !== trial.recipe.test_reserved
                ) {
                    issue =
                        "The training preview changed. Refresh before training.";
                    return;
                }
                pin = preview.recipe_sha256;
                previewing = false;
            }
            const next =
                action === "select" && comparison && review
                    ? await studio.post<Trial>(
                          route + "/" + comparison.other.run + "/select",
                          {
                              approved: true,
                              review_sha256: review.sha256,
                              regressions: comparison.losses.length,
                          },
                      )
                    : action === "read"
                      ? await studio.api<Trial>(route)
                      : action === "stop"
                        ? await studio.post<Trial>(
                              route + "/" + attempt?.run_id + "/stop",
                              {},
                          )
                        : await studio.post<Trial>(route, {
                              recipe_sha256: pin,
                              ...order,
                              ...(review ? { compare_to: review.sha256 } : {}),
                              ...(review?.alternative_id
                                  ? { replace_id: review.alternative_id }
                                  : {}),
                              ...(names ? { label_names: names } : {}),
                              ...(examples ? { examples } : {}),
                              previous_id: attempt?.run_id ?? null,
                              run_id: crypto.randomUUID(),
                              approved: true,
                          });
            if (!valid()) return;
            const pair = modelChoice(next);
            if (
                action === "select" &&
                (!pair ||
                    !comparison ||
                    pair.current.run !== comparison.other.run ||
                    pair.current.adapter !== comparison.other.adapter ||
                    pair.other.run !== comparison.current.run ||
                    pair.other.adapter !== comparison.current.adapter ||
                    next.review?.sha256 === review?.sha256)
            )
                throw new Error();
            if (
                action === "start" &&
                review &&
                review.active_id !== next.review?.active_id
            )
                throw new Error();
            if (
                source &&
                (next.recipe.dataset_id !== source ||
                    next.recipe.split !== "dev" ||
                    (action === "start" &&
                        (next.recipe_sha256 !== pin ||
                            next.recipe.order_balance !==
                                (calculate ? "v1" : undefined))) ||
                    !!next.recipe.label_names_sha256 !== !!next.label_names ||
                    (dev && next.recipe.audit_sha256 !== dev) ||
                    !next.recipe.test_reserved ||
                    !next.recipe.label_count ||
                    (next.result &&
                        (!validReview(
                            next.result.review_qa,
                            next.recipe.cases,
                        ) ||
                            next.result.rows.length !== next.recipe.cases ||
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
            if (
                action === "start" ||
                next.attempt?.run_id !== attempt?.run_id
            ) {
                draft = undefined;
                balance = undefined;
                rows = [];
                reviewed = false;
                editing = false;
                extraIssue = "";
            }
            if (action !== "read" || next.review?.sha256 !== review?.sha256)
                replacePin = "";
            trial = next;
            if (next.attempt?.status === "running")
                timer = timers.setTimeout(() => void update(), 1000);
        } catch (error) {
            if (valid()) {
                if (
                    previewing &&
                    rows.length &&
                    error instanceof ApiError &&
                    error.status === 409
                ) {
                    extraIssue = error.message;
                    reviewed = false;
                    return;
                }
                if (source) trial = undefined;
                issue =
                    source && error instanceof ApiError && error.status === 409
                        ? error.message
                        : "Couldn’t confirm the run. Refresh before trying again.";
            }
        } finally {
            if (valid()) {
                writing = false;
                switching = false;
            }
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
            if (
                alive &&
                epoch === studio.epoch &&
                (trial?.result_id === id ||
                    (trial?.result?.previous?.run_id === id && choice))
            )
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
        if (!running && !busy) void update();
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
                {#if dataset && studio.workspace?.private_mcp_directory}
                    <McpLauncher datasetId={dataset} quiet />
                {/if}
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
                {#if trial.can_calculate_balance && trial.can_predict}
                    {#if !running && trial.ready && studio.workspace?.workspace_role !== "viewer"}
                        <label
                            class="mt-1 flex cursor-pointer items-start gap-2 text-sm"
                        >
                            <input
                                class="mt-1 accent-primary"
                                type="checkbox"
                                disabled={busy}
                                checked={calculate}
                                aria-label="Calculate order balance"
                                onchange={(e) =>
                                    (balance = e.currentTarget.checked)}
                            />
                            <span class="grid gap-0.5">
                                <span class="font-medium">
                                    Calculate order balance
                                </span>
                                <span class="text-xs text-muted-foreground">
                                    Add Stock − Reserved − Order to each input.
                                    The model still decides using QA and
                                    quantities.
                                </span>
                            </span>
                        </label>
                    {/if}
                    {#if running && trial.recipe.order_balance}
                        <span class="text-xs text-muted-foreground">
                            Training with order balance
                        </span>
                    {:else if trial.result && !choice && trial.result_balance}
                        <span class="text-xs text-muted-foreground">
                            The saved model uses order balance.
                        </span>
                    {/if}
                {/if}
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
                    disabled={busy}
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
                {#if rows.length}
                    <Button
                        size="sm"
                        variant="outline"
                        disabled={writing}
                        onclick={() => additions?.review()}
                    >
                        Review {rows.length}
                        {rows.length === 1 ? "example" : "examples"}
                    </Button>
                {:else}
                    <Button
                        size="sm"
                        class="h-10 rounded-full px-4"
                        variant={trial.result ? "outline" : "default"}
                        disabled={writing ||
                            downloading ||
                            disabled ||
                            predicting ||
                            scoring ||
                            requiresReview ||
                            !!warning}
                        onclick={() => update("start")}
                    >
                        {writing && !switching
                            ? "Starting…"
                            : trial.result
                              ? "Train again"
                              : "Train and compare"}
                    </Button>
                {/if}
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
        {#if choice && trial.review && !running}
            {@const pin = trial.review.sha256}
            {#key pin}
                <ModelReview
                    {trial}
                    {choice}
                    {busy}
                    canSelect={studio.connected &&
                        !issue &&
                        studio.workspace?.workspace_role !== "viewer"}
                    onselect={() => update("select")}
                    download={adapter}
                />
                {#if trial.ready && studio.workspace?.workspace_role !== "viewer"}
                    <label
                        class="flex items-start gap-2 text-xs text-muted-foreground"
                    >
                        <input
                            type="checkbox"
                            class="mt-0.5 accent-primary"
                            disabled={busy}
                            checked={replacePin === pin}
                            onchange={(e) =>
                                (replacePin = e.currentTarget.checked
                                    ? pin
                                    : "")}
                        />
                        If training succeeds, replace only the inactive adapter ({choice.other.run.slice(
                            0,
                            8,
                        )}).
                    </label>
                {/if}
            {/key}
        {/if}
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
            {#if trial.recipe.added_examples && !running}
                <p class="text-xs text-muted-foreground">
                    {trial.recipe.added_examples.count} examples were added for this
                    run only. The next run starts with {original} rows. Import the
                    examples again to reuse them.
                </p>
            {/if}
            {#if trial.result && trial.can_predict && trial.ready && !running && limit > 0 && studio.workspace?.workspace_role !== "viewer"}
                {#key attempt?.run_id}
                    <Additions
                        bind:this={additions}
                        bind:rows
                        bind:approved={reviewed}
                        bind:editing
                        {limit}
                        held={active}
                        labels={trial.coverage
                            .filter((row) => row.train > 0)
                            .map((row) => row.label)}
                        names={trial.label_names}
                        submit={() => update("start")}
                        bind:issue={extraIssue}
                        disabled={writing ||
                            disabled ||
                            predicting ||
                            scoring ||
                            downloading}
                        canStart={!protect &&
                            !warning &&
                            !issue &&
                            studio.connected}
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
                    class="h-auto min-h-8 max-w-full rounded-full px-4 py-1 whitespace-normal"
                    aria-expanded={expanded}
                    onclick={() => (expanded = !expanded)}
                >
                    {expanded ? "Hide results" : "Review results"} · {choice
                        ? "New model · "
                        : ""}{result.tuned.correct}/{result.rows.length} correct
                </Button>
                <div class="flex flex-wrap gap-1">
                    <Button
                        size="sm"
                        variant="ghost"
                        onclick={() =>
                            studio.saveJson(
                                {
                                    run_id: id,
                                    ...(choice
                                        ? { review: trial?.review }
                                        : {}),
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
                    {#if !choice}
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={downloading || writing}
                            onclick={() => adapter(id)}
                        >
                            Download adapter
                        </Button>
                    {/if}
                </div>
            </div>
            <p class="text-xs text-muted-foreground">
                {#if attempt?.run_id === id}Completed in {attempt.seconds.toFixed(
                        1,
                    )}s.{:else}Last completed run.{/if}
                {choice
                    ? "The report shows the latest training run. You can test both models below."
                    : trial.review
                      ? "Retraining keeps this model for predictions until you switch."
                      : dataset
                        ? "A successful run replaces this adapter. Studio keeps the previous scores for comparison."
                        : "Save both files before the next successful run replaces them."}
            </p>
            {#if dataset && trial.can_predict && !running && trial.ready && !issue}
                {#key choice?.current.run ?? id}
                    <Prediction
                        {dataset}
                        run={choice?.current.run ?? id}
                        adapter={choice?.current.adapter ??
                            result.adapter_sha256}
                        labelNames={choice
                            ? choice.current.names
                            : trial.label_names}
                        active={!!choice}
                        disabled={disabled || writing || scoring}
                        bind:pending={predicting}
                    />
                {/key}
                {#key id}
                    {#if result.labels}
                        <Evaluation
                            pair={choice && trial.review && result.previous
                                ? {
                                      pin: trial.review.sha256,
                                      active: trial.review.active_id,
                                      earlier: {
                                          run: result.previous.run_id,
                                          adapter:
                                              result.previous.adapter_sha256,
                                      },
                                  }
                                : undefined}
                            run={{
                                dataset,
                                run: id,
                                adapter: result.adapter_sha256,
                                labels: result.labels,
                                names: trial.label_names,
                            }}
                            disabled={disabled || writing || predicting}
                            bind:pending={scoring}
                            bind:recent
                            improve={limit > 0
                                ? (code) => additions?.suggest(code)
                                : undefined}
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
