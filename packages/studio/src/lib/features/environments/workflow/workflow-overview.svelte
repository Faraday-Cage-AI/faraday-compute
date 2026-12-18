<!--
    @component
    An environment's saved work: what the data holds, comparisons, learning drafts and job
    plans made from it, the next step and whether training compute is set up. Without
    `activity` it says the saved work could not be loaded and offers to try again. A
    source whose permission blocks new use disables new comparisons and drafts.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import { resolve } from "$app/paths";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { openPlan } from "#lib/features/plans/open.ts";
    import DraftDisclosure from "#lib/features/training/draft-disclosure.svelte";
    import {
        openLearningDraft,
        openNewLearningDraft,
    } from "#lib/features/training/open.ts";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import HarborTraining from "./harbor-training.svelte";
    import { compareEnvironment, openEnvironmentReport } from "../open.ts";
    import SourcePermissionNote from "../source-permission-note.svelte";
    import { sourceUseDisabledReason } from "../source-permission.ts";
    import type {
        WorkflowActivity,
        WorkflowCollection,
        WorkflowEnvironment,
    } from "./types.ts";
    import {
        comparisonCosts,
        comparisonScore,
        draftSummary,
        environmentProtocol,
        planSummary,
        reviewedTasks,
        workflowCollectionNotice,
        workflowEmptyText,
        workflowNextStep,
        workflowTally,
        type NextStepAction,
    } from "./workflow.ts";

    interface Props {
        environment: WorkflowEnvironment;
        activity: WorkflowActivity | null;
        /** Reads the environment and its saved work again. */
        onrefresh: () => unknown;
    }

    let { environment, activity, onrefresh }: Props = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const blockedReason = $derived(
        sourceUseDisabledReason(activity?.source_eligibility),
    );
    const blocked = $derived(blockedReason !== undefined);

    function next(action: NextStepAction) {
        if (action.kind === "refresh") return onrefresh();
        if (action.kind === "report")
            return openEnvironmentReport(studio, action.runId);
        compareEnvironment(studio, environment.id);
    }

    function newDraft(method: "sft_env" | "grpo_env") {
        openNewLearningDraft(studio, { method, datasetId: environment.id });
    }
</script>

{#snippet notice(collection: WorkflowCollection<unknown>, label: string)}
    {@const n = workflowCollectionNotice(collection, label)}
    {#if n.alert}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Description>{n.alert}</Alert.Description>
        </Alert.Root>
    {/if}
    {#if n.hint}
        <p class="text-xs text-muted-foreground">{n.hint}</p>
    {/if}
{/snippet}

{#snippet empty(collection: WorkflowCollection<unknown>, noun: string)}
    {@const text = workflowEmptyText(collection, noun)}
    {#if text}
        <p class="text-sm text-muted-foreground">{text}</p>
    {/if}
{/snippet}

{#if !activity}
    <section
        class="flex flex-col items-start gap-2"
        aria-label="Workflow overview"
    >
        <h3 class="text-sm font-medium">Saved work</h3>
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Description>
                Could not load this workflow's saved work. Data details remain
                available below.
            </Alert.Description>
        </Alert.Root>
        <ActionButton variant="outline" action={onrefresh}>
            Try again
        </ActionButton>
    </section>
{:else}
    {@const a = activity}
    {@const step = workflowNextStep(a)}
    {@const source = a.source_eligibility}
    <section class="flex flex-col gap-4" aria-label="Workflow overview">
        {#key environment.id}
            <HarborTraining {environment} {blocked} />
        {/key}
        <div class="flex items-center justify-between gap-2">
            <h3 class="text-sm font-medium">Saved work</h3>
            <ActionButton variant="ghost" size="sm" action={onrefresh}>
                Refresh workflow
            </ActionButton>
        </div>
        <dl class="grid gap-2 sm:grid-cols-3">
            <div class="flex flex-col rounded-md border p-3">
                <dt class="text-xs text-muted-foreground">Reviewed data</dt>
                <dd class="font-medium">
                    {reviewedTasks(environment)} tasks
                </dd>
                <dd class="text-xs text-muted-foreground">
                    {environment.counts.train} train · {environment.counts.dev}
                    dev · {environment.counts.test} test
                </dd>
            </div>
            <div class="flex flex-col rounded-md border p-3">
                <dt class="text-xs text-muted-foreground">Comparisons</dt>
                <dd class="font-medium">
                    {workflowTally(a.comparisons, "run")}
                </dd>
            </div>
            <div class="flex flex-col rounded-md border p-3">
                <dt class="text-xs text-muted-foreground">Training</dt>
                <dd class="font-medium">{workflowTally(a.drafts, "draft")}</dd>
                <dd class="text-xs text-muted-foreground">
                    {workflowTally(a.plans, "job plan")}
                </dd>
            </div>
        </dl>
        {#if source.usable}
            <DraftDisclosure
                title={source.state === "eligible"
                    ? "Source permissions checked"
                    : "Review data permissions"}
            >
                <SourcePermissionNote status={source} />
            </DraftDisclosure>
        {:else}
            <SourcePermissionNote status={source} />
        {/if}
        <div
            class="flex flex-wrap items-center justify-between gap-3 rounded-md border bg-muted/40 p-3"
        >
            <div>
                <h3 class="text-sm font-medium">{step.title}</h3>
                {#if step.text}
                    <p class="text-sm text-muted-foreground">{step.text}</p>
                {/if}
            </div>
            {#if step.action}
                {@const action = step.action}
                <ActionButton action={() => next(action)}>
                    {action.label}
                </ActionButton>
            {/if}
        </div>

        <section class="flex flex-col gap-2">
            <div class="flex items-center justify-between gap-2">
                <h3 class="text-sm font-medium">Comparisons</h3>
                <ActionButton
                    variant="ghost"
                    size="sm"
                    disabled={blocked}
                    title={blockedReason}
                    action={() => compareEnvironment(studio, environment.id)}
                >
                    New comparison
                </ActionButton>
            </div>
            {@render notice(a.comparisons, "Comparisons")}
            {#each a.comparisons.items as run (run.id)}
                <article
                    class="flex flex-wrap items-start justify-between gap-3 rounded-md border p-3"
                >
                    <div class="flex min-w-0 flex-col gap-1">
                        <div class="flex flex-wrap gap-1">
                            <StatusBadge status={run.state} />
                            <StatusBadge status={run.split} />
                            <StatusBadge status={run.evidence_kind} />
                        </div>
                        <h4 class="font-medium break-words">
                            {run.models.join(" · ")}
                        </h4>
                        <p class="text-sm text-muted-foreground">
                            {environmentProtocol(run.protocol)} · {timestamp(
                                run.created_at,
                            )}
                        </p>
                        <div class="flex flex-col text-sm">
                            {#each run.summary as score, index (index)}
                                <span>
                                    <strong class="font-medium">
                                        {modelLabel(score.model)}
                                    </strong>
                                    {comparisonScore(score)}
                                </span>
                            {/each}
                        </div>
                        <p class="text-xs text-muted-foreground">
                            {comparisonCosts(run)}
                        </p>
                    </div>
                    <Button
                        variant="outline"
                        size="sm"
                        onclick={() => openEnvironmentReport(studio, run.id)}
                    >
                        View report
                    </Button>
                </article>
            {:else}
                {@render empty(a.comparisons, "comparisons")}
            {/each}
        </section>

        <section class="flex flex-col gap-2">
            <div class="flex flex-wrap items-center justify-between gap-2">
                <h3 class="text-sm font-medium">Learning drafts</h3>
                <div class="flex flex-wrap gap-1">
                    <ActionButton
                        variant="ghost"
                        size="sm"
                        disabled={blocked}
                        title={blockedReason}
                        action={() => newDraft("sft_env")}
                    >
                        New SFT draft
                    </ActionButton>
                    <ActionButton
                        variant="ghost"
                        size="sm"
                        disabled={blocked}
                        title={blockedReason}
                        action={() => newDraft("grpo_env")}
                    >
                        New RL draft
                    </ActionButton>
                </div>
            </div>
            {@render notice(a.drafts, "Learning drafts")}
            {#each a.drafts.items as draft (draft.id)}
                <article
                    class="flex flex-wrap items-start justify-between gap-3 rounded-md border p-3"
                >
                    <div class="flex min-w-0 flex-col gap-1">
                        <h4 class="font-medium break-words">
                            {draft.spec.name}
                        </h4>
                        <p class="text-sm text-muted-foreground">
                            {draftSummary(draft)}
                        </p>
                        <small class="text-xs text-muted-foreground">
                            {draft.missing[0] ||
                                (draft.plan_id
                                    ? "Job plan saved"
                                    : "Ready for compute setup")}
                        </small>
                    </div>
                    <Button
                        variant="outline"
                        size="sm"
                        onclick={() =>
                            openLearningDraft(studio, {
                                id: draft.id,
                                name: draft.spec.name,
                            })}
                    >
                        Resume draft
                    </Button>
                </article>
            {:else}
                {@render empty(a.drafts, "learning drafts")}
            {/each}
        </section>

        <section class="flex flex-col gap-2">
            <h3 class="text-sm font-medium">Training job plans</h3>
            {@render notice(a.plans, "Job plans")}
            {#each a.plans.items as plan (plan.id)}
                <article
                    class="flex flex-wrap items-start justify-between gap-3 rounded-md border p-3"
                >
                    <div class="flex min-w-0 flex-col gap-1">
                        <div class="flex flex-wrap items-center gap-2">
                            <StatusBadge status={plan.status} />
                            {#if plan.draft_revision}
                                <span class="text-xs text-muted-foreground">
                                    Draft revision {plan.draft_revision}
                                </span>
                            {/if}
                        </div>
                        <h4 class="font-medium break-words">{plan.name}</h4>
                        <p class="text-sm text-muted-foreground">
                            {planSummary(plan)}
                        </p>
                    </div>
                    <Button
                        variant="outline"
                        size="sm"
                        onclick={() =>
                            openPlan(studio, {
                                id: plan.id,
                                spec: { name: plan.name, kind: "training" },
                            })}
                    >
                        Review job plan
                    </Button>
                </article>
            {:else}
                {@render empty(a.plans, "job plans")}
            {/each}
        </section>

        <div
            class="flex flex-wrap items-center justify-between gap-3 rounded-md border p-3"
        >
            <div>
                <h3 class="text-sm font-medium">Training compute</h3>
                <p class="text-sm text-muted-foreground">
                    {a.compute.cluster_configured
                        ? "Configured · readiness not checked"
                        : "Not configured"}
                </p>
            </div>
            <Button
                variant="outline"
                size="sm"
                href={resolve("/(app)/deployment")}
            >
                Open deployment
            </Button>
        </div>
        <p class="text-xs text-muted-foreground">
            Refreshed {timestamp(a.checked_at)}
        </p>
    </section>
{/if}
