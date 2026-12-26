<!--
    @component
    A managed training run or inference session: its status, stages and actions, the
    evaluation and serving measurements, training metrics, model files, recorded activity
    and compute charges. The run is read when the view opens and again every 3 seconds
    while no form is open; metrics are read again only when the run's metrics digest
    changes. Expanded sections, file lists and activity stay as they are across updates.
-->
<script lang="ts">
    import { hasExport } from "../models/identity.ts";
    import { untrack } from "svelte";
    import { checkpointRecovery } from "./checkpoint-recovery.ts";
    import { RunUpdates } from "./run-updates.ts";
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import CheckCircleIcon from "@lucide/svelte/icons/circle-check";
    import AlertCircleIcon from "@lucide/svelte/icons/circle-alert";
    import RunReceipt from "./run-receipt.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { openModelComparison } from "#lib/features/models/comparison.ts";
    import {
        openTrainedModel,
        tryOwnedModel,
    } from "#lib/features/models/open.ts";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { loadManagedFiles, type ManagedFiles } from "./files.ts";
    import RunPlan from "#lib/features/training/run-plan.svelte";
    import EvaluationCases from "./evaluation-cases.svelte";
    import InferenceCost from "./inference-cost.svelte";
    import ManagedRunFiles from "./managed-run-files.svelte";
    import ManagedStatusBadge from "./managed-status-badge.svelte";
    import {
        loadManagedActivity,
        managedActive,
        managedEvaluationRows,
        checkedEvaluationCases,
        managedLeaseNotice,
        managedPerformance,
        managedRunActions,
        managedRunMessage,
        managedStopMessage,
        managedStages,
        managedTrainingSummary,
        refreshManagedRuns,
        sessionTiming,
        startManagedRunPolling,
        stopManagedRun,
        syntheticTestRows,
        type ManagedActivity,
    } from "./managed.ts";
    import OrderCheck from "./order-check.svelte";
    import DatasetComparison from "../data/dataset-comparison.svelte";
    import { openManagedRunForm } from "./run-form.ts";
    import { orderEndpoint } from "./order-check.ts";
    import TrainingSteps from "./training-steps.svelte";
    import MetricsPanel from "./metrics-panel.svelte";
    import DevelopmentChecks from "./development-checks.svelte";
    import { newManagedMetricsView, refreshManagedMetrics } from "./metrics.ts";
    import { openLearningDraft, openManagedRun } from "./open.ts";
    import { openSavedServing } from "./serving.ts";
    import type { ManagedRun } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const id = untrack(() => detail.params?.id ?? "");
    const key = untrack(() => detail.key);
    const epoch = untrack(() => studio.epoch);

    let updates = $state.raw(new RunUpdates());
    let paused = $state(false);
    let live = $state("");
    let now = $state(Date.now());
    let files = $state<ManagedFiles | null>(null);
    let activity = $state<ManagedActivity[] | null>(null);
    const metrics = $state(newManagedMetricsView(id));

    // The loaded list keeps only the newest 100 runs, so the open run keeps its own copy,
    // and the newer revision of the two shows.
    let own = $state<ManagedRun | null>(null);
    const run = $derived.by(() => {
        const listed = studio.managed.items.find((r) => r.id === id) ?? null;
        if (!own) return listed;
        if (!listed) return own;
        return (listed.revision ?? -1) >= (own.revision ?? -1) ? listed : own;
    });

    /** Keeps `r` as the open run unless a newer revision is already shown. */
    function adopt(r: ManagedRun | null) {
        if (!r || r.id !== id || !current()) return;
        if ((own?.revision ?? -1) <= (r.revision ?? -1)) own = r;
    }
    const actions = $derived(
        run ? managedRunActions(run, studio.managed, now) : null,
    );
    const timing = $derived(run ? sessionTiming(run, now) : []);
    const performance = $derived(
        run ? managedPerformance(run.progress ?? {}) : null,
    );
    // Only the detail response includes the per-token calculation. List polling
    // can return the same revision without those fields.
    const cost = $derived(
        own?.revision === run?.revision &&
            own?.compute?.find((c) => c.stage === "serving")
                ?.recorded_charge_usd ===
                run?.compute?.find((c) => c.stage === "serving")
                    ?.recorded_charge_usd
            ? own?.inference_cost
            : undefined,
    );
    const reviewCharges = untrack(() => detail.params?.section === "charges");
    const reviewBudget = untrack(() => detail.params?.section === "budget");

    const current = () =>
        epoch === studio.epoch &&
        studio.connected &&
        studio.detail?.key === key;

    // Only this open detail read has checked access to any separate evaluation.
    // Listing the same revision does not refresh that evidence.
    const recovery = $derived(
        current() && !live && own && run && own.revision === run.revision
            ? checkpointRecovery(own)
            : null,
    );

    const canReview = $derived(
        studio.workspace?.workspace_role === "admin" ||
            studio.workspace?.workspace_role === "operator",
    );
    const reviewEvaluation = $derived(
        canReview && recovery?.state === "review_evaluation",
    );
    const reviewRetry = $derived(
        canReview && recovery?.state === "review_retry",
    );

    async function recheckBudget() {
        await refreshManagedRuns(studio);
        if (current() && studio.managed.catalog?.inference_budget_unavailable)
            studio.notify("The request budget still needs review.", true);
    }

    async function continueWithReward() {
        // Detail polling can see the artifact before the list has refreshed its catalog.
        await refreshManagedRuns(studio);
        if (!current() || studio.form || run?.phase !== "artifact_ready")
            return;
        openManagedRunForm(studio, { rewardRunId: id });
    }

    function refreshMetrics(r: ManagedRun) {
        if (r.serving_from) return;
        return refreshManagedMetrics(studio, metrics, r, current);
    }

    function retryMetrics() {
        if (!run || !current() || metrics.pending || !metrics.paused) return;
        metrics.updates.reset();
        metrics.paused = false;
        void refreshMetrics(run);
    }

    function retryRead() {
        live = "";
        paused = false;
        updates = new RunUpdates();
    }

    // One owner for the initial read and subsequent updates. Opening a form
    // cancels the read without losing the gateway's requested wait.
    $effect(() => {
        const schedule = updates;
        if (studio.form || !current()) return;
        return untrack(() =>
            startManagedRunPolling(
                studio,
                id,
                (text, stopped) => {
                    live = text;
                    paused = stopped;
                },
                (r) => {
                    now = Date.now();
                    adopt(r);
                    // A slow chart must not stall the next status poll.
                    void refreshMetrics(r);
                },
                schedule,
                true,
            ),
        );
    });

    async function showFiles() {
        const loadedFiles = await loadManagedFiles(studio, id);
        if (current()) files = loadedFiles;
    }

    async function showActivity() {
        const events = await loadManagedActivity(studio, id);
        if (events && current()) activity = events;
    }
</script>

{#if live}
    <Alert.Root class="mb-4" variant={paused ? "destructive" : "default"}>
        <Alert.Title>{live}</Alert.Title>
        {#if run}
            <Alert.Description>Showing the last saved run.</Alert.Description>
        {/if}
        {#if paused}
            <Alert.Action>
                <Button size="sm" variant="outline" onclick={retryRead}>
                    Refresh run
                </Button>
            </Alert.Action>
        {/if}
    </Alert.Root>
{/if}
{#if !run && !paused}
    <div class="flex flex-col gap-2" aria-busy="true">
        <span class="sr-only">Loading run…</span>
        <Skeleton class="h-6 w-40" />
        <Skeleton class="h-16 w-full" />
    </div>
{:else if run}
    {@const progress = run.progress ?? {}}
    {@const evaluation = progress.evaluation}
    <div class="flex flex-col gap-5 text-sm">
        {#if reviewCharges}
            <RunReceipt {run} expanded />
            {#if cost}<InferenceCost {cost} />{/if}
        {/if}
        {#if run.serving_from || run.learning_draft}
            <div class="flex flex-wrap items-center gap-3">
                {#if run.serving_from}
                    {@const parent = run.serving_from}
                    <Button
                        variant="link"
                        size="sm"
                        class="h-auto px-0"
                        onclick={() => openManagedRun(studio, { id: parent })}
                    >
                        View training run
                    </Button>
                    {#if run.evaluation_only && evaluation}
                        <Button
                            variant="outline"
                            size="sm"
                            onclick={() =>
                                openModelComparison(studio, parent, true)}
                        >
                            Compare with base
                        </Button>
                    {/if}
                {/if}
                {#if run.learning_draft}
                    {@const draft = run.learning_draft}
                    <Button
                        variant="link"
                        size="sm"
                        class="h-auto px-0"
                        onclick={() =>
                            openLearningDraft(studio, {
                                id: draft.id,
                                name: draft.name,
                            })}
                    >
                        From draft: {draft.name}
                    </Button>
                    <span class="text-xs text-muted-foreground">
                        Revision {draft.revision}
                    </span>
                {/if}
            </div>
        {/if}

        <section aria-label="Status" class="flex flex-col gap-3">
            <div class="flex flex-wrap items-center gap-2">
                <ManagedStatusBadge {run} />
                <span class="text-xs text-muted-foreground">
                    {timestamp(run.updated_at)}
                </span>
            </div>
            <p>{managedRunMessage(run, recovery?.state === "graded")}</p>
            {#if run.serving_from && !run.stop_requested && managedActive(run) && timing.length}
                <dl
                    aria-label="Session timing"
                    class="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"
                >
                    {#each timing as [label, value] (label)}
                        <div class="flex gap-1">
                            <dt>{label}</dt>
                            <dd class="font-medium text-foreground">{value}</dd>
                        </div>
                    {/each}
                </dl>
            {/if}
            {#if recovery?.state === "graded"}
                {@const score = recovery.recheck_score}
                <div
                    role="group"
                    aria-label="Separate evaluation"
                    class="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3"
                >
                    <div>
                        <p class="font-medium tabular-nums">
                            Recheck · {score.passed} / {score.total} · {score.gate_passed
                                ? "Gate passed"
                                : "Gate failed"}
                        </p>
                        <p class="text-xs text-muted-foreground">
                            {score.max_tokens} output tokens max
                        </p>
                    </div>
                    <Button
                        size="sm"
                        variant="outline"
                        onclick={() =>
                            openManagedRun(studio, { id: score.run_id })}
                    >
                        View recheck
                    </Button>
                </div>
            {:else if run.phase === "failed" && progress.capacity_retry && "run_id" in progress.capacity_retry}
                {@const session = progress.capacity_retry.run_id}
                <div>
                    <Button
                        size="sm"
                        variant="outline"
                        onclick={() => openManagedRun(studio, { id: session })}
                    >
                        Open retry session
                    </Button>
                </div>
            {:else if progress.reason && !recovery && !progress.capacity_retry && !managedStopMessage(run) && !(run.phase === "evaluation_failed" && progress.reason === "Held-out evaluation did not pass")}
                <Alert.Root
                    variant={run.phase === "stopped" &&
                    progress.reason === "Stopped by request"
                        ? "default"
                        : "destructive"}
                >
                    <Alert.Description>{progress.reason}</Alert.Description>
                </Alert.Root>
            {/if}
            <ol
                aria-label="Stages"
                class="grid grid-cols-2 overflow-hidden rounded-xl border bg-muted/20 sm:grid-cols-4"
            >
                {#each managedStages(run, Boolean(actions?.warm)) as stage (stage.label)}
                    {@const missed =
                        stage.label === "Evaluation" &&
                        run.phase === "evaluation_failed"}
                    <li
                        class="grid gap-1 px-3 py-2.5 even:border-l nth-[n+3]:border-t sm:not-first:border-l sm:nth-[n+3]:border-t-0"
                    >
                        <small
                            class="flex items-center gap-1.5 text-xs text-muted-foreground"
                        >
                            {#if missed}
                                <AlertCircleIcon
                                    aria-hidden="true"
                                    class="size-3.5 text-destructive"
                                />
                            {:else if stage.done}
                                <CheckCircleIcon
                                    aria-hidden="true"
                                    class="size-3.5 text-success"
                                />
                            {/if}
                            {stage.label === "Evaluation" && recovery
                                ? "Original test"
                                : stage.label}
                        </small>
                        <strong
                            class={cn(
                                "text-sm font-medium tabular-nums",
                                missed && "text-destructive",
                            )}
                        >
                            {stage.label === "Evaluation" && recovery
                                ? "Not run"
                                : stage.value}
                        </strong>
                    </li>
                {/each}
            </ol>
            {#if run.request?.weights_from && !run.serving_from}
                {@const parent = run.request.weights_from.run_id}
                <div class="flex flex-wrap items-center gap-x-2 text-sm">
                    <span>Fresh optimizer · Started from</span>
                    <Button
                        variant="link"
                        size="sm"
                        onclick={() => openTrainedModel(studio, { id: parent })}
                    >
                        Checkpoint {parent.slice(0, 8)}
                    </Button>
                </div>
            {/if}
            {#if run.workflow}
                {#key run.id}<RunPlan
                        customer={run?.customer_compute}
                        rates={run.serving_from ? undefined : run.gpu_rates}
                        instance={run.request?.instance_type}
                        plan={run.workflow}
                        action={run.next_action}
                        runId={run.id}
                    />{/key}
            {/if}
            {#if orderEndpoint(run, now)}
                {#key run.id}<OrderCheck {run} />{/key}
            {/if}
            {#if run.phase === "artifact_ready" && run.request?.recipe.method === "reward"}
                <ActionButton action={continueWithReward}>
                    Continue RLHF with GRPO
                </ActionButton>
            {/if}
            {#if actions}
                <div
                    role="group"
                    aria-label="Run actions"
                    class="flex flex-wrap gap-2"
                >
                    {#if actions.warm}
                        {@const warm = actions.warm}
                        <ActionButton
                            action={() => tryOwnedModel(studio, warm.id)}
                        >
                            Try model
                        </ActionButton>
                    {/if}
                    {#if actions.session}
                        {@const session = actions.session}
                        <Button
                            variant={actions.warm ? "outline" : "default"}
                            onclick={() => openManagedRun(studio, session)}
                        >
                            View session
                        </Button>
                    {:else if actions.recheckBudget}
                        <ActionButton variant="outline" action={recheckBudget}>
                            Recheck budget
                        </ActionButton>
                    {:else if actions.serve}
                        <ActionButton
                            action={() => openSavedServing(studio, run)}
                        >
                            Start inference
                        </ActionButton>
                    {/if}
                    {#if actions.tryModel}
                        <ActionButton
                            action={() => tryOwnedModel(studio, run.id)}
                        >
                            Try model
                        </ActionButton>
                    {/if}
                    {#if hasExport(run)}
                        <Button
                            variant={reviewEvaluation || reviewRetry
                                ? "default"
                                : "outline"}
                            class="h-auto max-w-full whitespace-normal"
                            onclick={() =>
                                openTrainedModel(
                                    studio,
                                    {
                                        id: run.id,
                                        name: run.request?.name,
                                        base_model: run.request?.model,
                                    },
                                    { reviewEvaluation },
                                )}
                        >
                            {#if reviewEvaluation}
                                Check evaluation cost
                            {:else if reviewRetry}
                                Review GPU retry
                            {:else if !recovery && run.phase === "failed" && progress.provider_status === "capacity_unavailable" && run.request?.serving_requests === 0 && !progress.evaluation}
                                View saved model and evaluation
                            {:else}
                                View saved model
                            {/if}
                        </Button>
                    {/if}
                    {#if actions.files}
                        <ActionButton variant="outline" action={showFiles}>
                            Model files
                        </ActionButton>
                    {/if}
                    <ActionButton variant="outline" action={showActivity}>
                        Activity
                    </ActionButton>
                    <McpLauncher goal="runs" runId={run.id} />
                    {#if actions.stop && studio.workspace?.workspace_role !== "viewer"}
                        <ActionButton
                            variant="ghost"
                            disabled={actions.stopping}
                            action={async () =>
                                adopt(await stopManagedRun(studio, run.id))}
                        >
                            {actions.stopping ? "Stopping…" : "Stop run"}
                        </ActionButton>
                    {/if}
                </div>
            {/if}
        </section>

        {#if reviewBudget}
            <RunReceipt {run} expanded />
        {/if}
        {#if evaluation}
            {@const testRows = syntheticTestRows(evaluation)}
            {@const cases =
                own?.revision === run.revision
                    ? checkedEvaluationCases(own?.evaluation_cases, evaluation)
                    : undefined}
            <section aria-label="Evaluation" class="flex flex-col gap-2">
                <h3 class="text-sm font-medium">Evaluation</h3>
                <KeyValues entries={managedEvaluationRows(evaluation)} />
                {#if cases}
                    <EvaluationCases {cases} {id} />
                {:else if testRows}
                    <details class="rounded-md border p-3 text-sm">
                        <summary class="cursor-pointer font-medium">
                            Review failed synthetic cases ({evaluation.total -
                                evaluation.passed})
                        </summary>
                        <p class="mt-2 text-muted-foreground">
                            Rows in the test split, starting at 1.
                        </p>
                        {#if testRows.incorrect.length}
                            <p class="mt-2 font-medium">
                                Wrong answers ({testRows.incorrect.length})
                            </p>
                            <p
                                class="max-h-32 overflow-auto font-mono text-xs leading-relaxed"
                            >
                                {testRows.incorrect.join(", ")}
                            </p>
                        {/if}
                        {#if testRows.errors.length}
                            <p class="mt-2 font-medium">
                                Request or response errors ({testRows.errors
                                    .length})
                            </p>
                            <p
                                class="max-h-32 overflow-auto font-mono text-xs leading-relaxed"
                            >
                                {testRows.errors.join(", ")}
                            </p>
                        {/if}
                    </details>
                {/if}
                {#if run.request?.source?.kind === "datasets"}
                    <DatasetComparison
                        dataset={run.request.source.id}
                        model={progress.endpoint?.model}
                    />
                {/if}
            </section>
        {/if}
        {#if cost && !reviewCharges}
            <InferenceCost {cost} />
        {/if}
        {#if performance?.entries.length}
            <section
                aria-label="Serving performance"
                class="flex flex-col gap-2"
            >
                <h3 class="text-sm font-medium">Serving performance</h3>
                <KeyValues entries={performance.entries} />
                {#if performance.note}
                    <small class="text-xs text-muted-foreground">
                        {performance.note}
                    </small>
                {/if}
            </section>
        {/if}
        {#if managedTrainingSummary(run)}
            <p class="text-muted-foreground">{managedTrainingSummary(run)}</p>
        {/if}
        {#if managedLeaseNotice(run)}
            <p class="text-muted-foreground">{managedLeaseNotice(run)}</p>
        {/if}

        {#if !run.serving_from}
            {#if run.private_steps && run.request?.recipe.method === "sft"}
                <TrainingSteps {id} {current} />
            {/if}
            {#if run.workflow?.development_samples}
                {#key run.id}
                    <DevelopmentChecks
                        id={run.id}
                        {current}
                        plan={run.workflow.development_samples}
                        stopped={Boolean(run.stop_requested) ||
                            ["attention", "stopping", "failed"].includes(
                                run.phase ?? "",
                            )}
                    />
                {/key}
            {/if}
            {#if !live || metrics.data || metrics.error || metrics.pending}
                <MetricsPanel view={metrics} retry={retryMetrics} />
            {/if}
        {/if}

        {#if files}
            {#key files}<ManagedRunFiles {files} />{/key}
        {/if}
        {#if activity}
            <section aria-label="Recorded activity" class="flex flex-col gap-2">
                <h3 class="text-sm font-medium">Recorded activity</h3>
                <ol class="flex flex-col gap-1">
                    {#each activity as entry, index (index)}
                        <li class="flex justify-between gap-2">
                            <strong>{entry.label}</strong>
                            <small class="text-muted-foreground">
                                {entry.at}
                            </small>
                        </li>
                    {/each}
                </ol>
            </section>
        {/if}

        {#if !reviewCharges && !reviewBudget}
            <RunReceipt {run} />
        {/if}
    </div>
{/if}
