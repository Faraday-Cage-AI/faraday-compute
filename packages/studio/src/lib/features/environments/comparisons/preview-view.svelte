<!--
    @component
    "Review comparison": the plan the server prepared, its destinations, recording
    settings and conservative holds. Nothing has run or been charged. Approving starts
    the run once, with its own run ID; personal provider keys stay in this view only and
    are cleared together as soon as the run is submitted.
-->
<script lang="ts">
    import RefreshCw from "@lucide/svelte/icons/refresh-cw";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { untrack } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Checkbox } from "#lib/components/ui/checkbox/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { Label } from "#lib/components/ui/label/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openEnvironmentReport } from "../open.ts";
    import RulesPreview from "../workflow/rules-preview.svelte";
    import CaptureSettings from "./capture-settings.svelte";
    import Contracts from "./contracts.svelte";
    import Issues from "./issues.svelte";
    import {
        comparisonProviders,
        environmentLoadTest,
        environmentProtocol,
    } from "./messages.ts";
    import { comparisonHeaders, PersonalKeyError } from "./personal-keys.ts";
    import ReadinessCard from "./readiness-card.svelte";
    import PromptSearch from "./prompt-search.svelte";
    import {
        editPreview,
        recheckPreview,
        submitComparison,
        type SubmissionStatus,
    } from "./run.ts";
    import { endpointConfig, type ComparisonPlan } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const runId = untrack(() => detail.params?.run ?? "");

    const preview = $derived(
        studio.environmentPreview?.runId === runId
            ? studio.environmentPreview
            : null,
    );
    const plan = $derived((preview?.plan ?? {}) as ComparisonPlan);
    const spec = $derived(plan.spec ?? {});
    const providers = $derived(spec.personal_providers ?? []);
    const blockers = $derived(plan.blockers ?? []);
    const accepting = $derived(
        plan.worker?.running &&
            plan.worker.accepting &&
            !plan.worker.last_error,
    );
    const ready = $derived(
        !blockers.length && (!plan.test_used || plan.resume) && accepting,
    );
    const issues = $derived(Array.isArray(plan.issues) ? plan.issues : []);
    const destinations = $derived(
        (spec.models ?? []).flatMap((name) => {
            if (plan.resume && !plan.resume.remaining_by_model[name]) return [];
            const endpoint = studio.endpoints.find(
                (e) => endpointConfig(e).name === name,
            );
            return endpoint ? [endpointConfig(endpoint)] : [];
        }),
    );
    const facts = $derived<[string, string | number | undefined][]>([
        ...(environmentLoadTest(spec)
            ? ([
                  ["Measured trials per model", plan.measured_cases_per_model],
                  [
                      "Warm-up trials per model",
                      (plan.cases_per_model ?? 0) -
                          (plan.measured_cases_per_model ?? 0),
                  ],
                  ["Concurrent tasks", spec.concurrency],
                  ["Order seed", spec.seed],
              ] as [string, number | undefined][])
            : []),
        ["Request deadline", `${spec.deadline_seconds || 600} seconds`],
        ...(spec.task_deadline_ms
            ? ([
                  [
                      "On-time target per task",
                      `${spec.task_deadline_ms.toLocaleString()} ms`,
                  ],
              ] as [string, string][])
            : []),
        [
            "Task split",
            spec.split === "dev"
                ? "Development"
                : spec.split === "test"
                  ? "Held-out test"
                  : spec.split,
        ],
        ["Tool protocol", environmentProtocol(spec.protocol)],
        ["Data origin", plan.evidence_kind],
    ]);

    let approved = $state(false);
    // Personal keys live only in this component and are never put in the preview.
    let keys = $state<Record<string, string>>({});
    let keysUsed = $state(false);
    let submission = $state<SubmissionStatus>({ kind: "idle" });
    const monthlyBlock = $derived(
        (submission.kind === "rejected" ? submission.issues : issues).some(
            (issue) => issue.code === "monthly_budget",
        ),
    );
    const keyInputs: Record<string, HTMLInputElement | null> = {};

    function revealOutcome(node: HTMLElement) {
        node.focus({ preventScroll: true });
        node.scrollIntoView({ block: "start" });
    }

    async function run() {
        const current = preview;
        if (!current || current.started || current.needsReview)
            throw new Error(
                "Refresh the preview or inspect the saved report before starting another run.",
            );
        if (!approved)
            throw new Error(
                "Review and approve destinations and the request allowance first.",
            );
        let headers: Record<string, string>;
        try {
            headers = comparisonHeaders(current.runId, providers, keys);
        } catch (error) {
            if (error instanceof PersonalKeyError)
                keyInputs[error.provider]?.focus();
            throw error;
        }
        keys = {};
        keysUsed = true;
        await submitComparison(studio, current, headers, (status) => {
            submission = status;
            if (status.kind === "rejected") approved = false;
        });
    }
</script>

{#if !preview}
    <p class="text-sm text-muted-foreground">
        This comparison preview is no longer open. Start a new comparison to
        review it again.
    </p>
{:else}
    {@const p = preview}
    <div class="flex flex-col gap-4 text-sm">
        <div aria-live="polite" class="flex flex-col gap-2 empty:hidden">
            {#if submission.kind === "submitting"}
                <p>
                    Saving the approved run. You can close this panel and find
                    it in Recent comparisons.
                </p>
                <details class="text-xs text-muted-foreground">
                    <summary class="cursor-pointer">Run ID</summary>
                    <code class="break-all select-all">{p.runId}</code>
                </details>
            {:else if submission.kind !== "idle"}
                <div
                    tabindex="-1"
                    class="flex flex-col gap-2"
                    {@attach revealOutcome}
                >
                    {#if submission.kind === "rejected"}
                        <p class="text-muted-foreground">
                            No run started. Edit the comparison or refresh the
                            preview.
                        </p>
                        <Issues issues={submission.issues} />
                    {:else}
                        <Alert.Root variant="destructive">
                            <Alert.Title>
                                {submission.kind === "saved"
                                    ? "This run was saved. Check the report for progress."
                                    : "Submission outcome is unknown. Check the saved report before starting another run."}
                            </Alert.Title>
                        </Alert.Root>
                        <div>
                            <Button
                                variant="outline"
                                onclick={() =>
                                    openEnvironmentReport(studio, p.runId)}
                            >
                                Check saved report
                            </Button>
                        </div>
                        <details class="text-xs text-muted-foreground">
                            <summary class="cursor-pointer">
                                Run ID and details
                            </summary>
                            <code class="break-all select-all">{p.runId}</code>
                            <p class="break-words">{submission.message}</p>
                        </details>
                    {/if}
                </div>
            {/if}
        </div>

        {#if blockers.length}
            {#if issues.length}
                <Issues {issues} />
            {:else}
                <Alert.Root variant="destructive">
                    <Alert.Description>
                        {#each blockers as blocker, index (index)}
                            <p>{blocker}</p>
                        {/each}
                    </Alert.Description>
                </Alert.Root>
            {/if}
        {/if}

        <section
            aria-label="Budget allowance"
            class="flex flex-col gap-2 rounded-xl bg-muted p-4"
        >
            <div class="flex flex-wrap items-baseline justify-between gap-1">
                <h3 class="font-medium">Budget allowance</h3>
                <span class="text-xs text-muted-foreground tabular-nums">
                    {#if !plan.resume}{plan.unique_tasks_per_model ??
                            plan.cases_per_model ??
                            "–"} tasks per model ·
                    {/if}{plan.maximum_model_requests ?? "–"} requests max
                </span>
            </div>
            {#if monthlyBlock}
                <p class="text-muted-foreground">
                    No funds were reserved for this request.
                </p>
            {:else if p.started}
                <p class="text-muted-foreground">
                    Check the report for requests and holds.
                </p>
            {:else}
                {#each Object.entries(plan.budgets ?? {}) as [name, budget] (name)}
                    <div
                        class="flex flex-wrap items-baseline justify-between gap-1 border-t pt-2"
                    >
                        <span class="text-lg font-medium tabular-nums">
                            Up to {budgetMoney(budget.reserved_usd)} held
                        </span>
                        <span class="text-xs text-muted-foreground">
                            {name} · {budgetMoney(budget.available_usd)} available
                        </span>
                    </div>
                {:else}
                    <span class="text-muted-foreground">
                        No workspace hold listed. Check provider charges before
                        running.
                    </span>
                {/each}
                <p class="text-xs text-muted-foreground">
                    A hold reserves budget. See Inference for actual charges.
                </p>
            {/if}
        </section>
        {#if !accepting}
            <ReadinessCard worker={plan.worker} />
        {/if}
        {#if spec.blind_review}
            <p class="rounded-lg border bg-muted/30 p-3 text-sm">
                Rate the two replies side by side before seeing scores. Only
                retained, unredacted pairs qualify. Your votes stay separate
                from training and final tests.
            </p>
        {/if}
        {#if spec.prompt_search}<PromptSearch {plan} />{/if}
        <details class="flex flex-col gap-3">
            <summary class="cursor-pointer text-sm font-medium">
                Run settings{spec.split === "test"
                    ? " · Held-out test"
                    : spec.split === "dev"
                      ? " · Development"
                      : ""}
            </summary>
            <div class="flex flex-col gap-3 pt-2">
                <KeyValues entries={facts} />
                {#if accepting}
                    <ReadinessCard worker={plan.worker} />
                {/if}
            </div>
        </details>
        {#if plan.resume}
            <section
                aria-label="Resume comparison"
                class="flex flex-col gap-1 rounded-lg border p-3"
            >
                {#if plan.resume.retry_timeouts}
                    <h3 class="font-medium">Retry only timed-out requests</h3>
                    <p>
                        The provider may charge for both attempts. All received
                        answers keep their scores, including wrong answers.
                    </p>
                {:else}
                    <h3 class="font-medium">Continue this comparison</h3>
                    <p>
                        The original run keeps its results. The new hold covers
                        only the remaining {plan.resume.remaining_requests} requests.
                    </p>
                {/if}
                {#each Object.entries(plan.resume.remaining_by_model) as [name, count] (name)}
                    <p class="text-xs break-all text-muted-foreground">
                        {name} · {count} remaining
                    </p>
                {/each}
                {#if plan.resume.unresolved_cases}
                    <p>
                        {plan.resume.unresolved_cases} requests have unconfirmed outcomes.
                        They won’t run again. Affected scores will stay incomplete.
                    </p>
                {/if}
            </section>
        {:else}
            <RulesPreview {plan} />
        {/if}
        <Contracts {plan} />

        <section aria-label="Data goes to" class="flex flex-col gap-2">
            <h3 class="font-medium">Data goes to</h3>
            {#each destinations as destination, index (index)}
                <div class="flex flex-col gap-0.5 rounded-lg border p-2">
                    <strong class="font-medium">
                        {modelLabel(destination.name, destination.model)}
                    </strong>
                    {#if modelLabel(destination.name) !== destination.name}
                        <details class="text-xs text-muted-foreground">
                            <summary
                                class="cursor-pointer hover:text-foreground"
                            >
                                Endpoint ID
                            </summary>
                            <code class="wrap-anywhere select-all">
                                {destination.name}
                            </code>
                        </details>
                    {/if}
                    <small class="text-xs text-muted-foreground">
                        {destination.base_url}
                    </small>
                    {#if destination.aws?.inference_profile}
                        <small class="text-xs text-muted-foreground">
                            Processing regions: {(
                                destination.aws.inference_profile
                                    .destination_regions ?? []
                            ).join(", ")}
                        </small>
                    {/if}
                    <p class="text-xs text-muted-foreground">
                        {destination.data_policy_ref}
                    </p>
                </div>
            {/each}
        </section>

        <p class="text-xs leading-relaxed text-muted-foreground">
            Each destination receives task inputs, tool definitions and revealed
            results. Reference answers stay in this workspace. Confirm you can
            share this data.
        </p>

        <CaptureSettings {plan} />
        {#if !blockers.length && (!plan.test_used || plan.resume)}
            {#if !accepting}
                <p class="text-muted-foreground">
                    {plan.resume
                        ? "Go back to the saved report and try again when the worker has a free slot."
                        : "Refresh the preview when the worker has a free slot. Nothing has been submitted."}
                </p>
            {:else}
                {#if providers.length}
                    <section
                        aria-label="Keys for this run"
                        class="flex flex-col gap-2"
                    >
                        <h3 class="font-medium">Keys for this run</h3>
                        <p class="text-xs text-muted-foreground">
                            Your provider bills all calls to its models in this
                            comparison. Keys stay in workspace memory until the
                            run ends.
                        </p>
                        {#each providers as provider (provider)}
                            {@const label = comparisonProviders.get(provider)}
                            <div class="flex flex-col gap-1">
                                <Label for="comparison-{provider}-key">
                                    {label} API key
                                </Label>
                                <Input
                                    id="comparison-{provider}-key"
                                    type="password"
                                    required
                                    maxlength={1024}
                                    autocomplete="off"
                                    spellcheck={false}
                                    autocapitalize="none"
                                    disabled={keysUsed || p.started}
                                    bind:ref={
                                        () => keyInputs[provider] ?? null,
                                        (input) => (keyInputs[provider] = input)
                                    }
                                    bind:value={
                                        () => keys[provider] ?? "",
                                        (value) => (keys[provider] = value)
                                    }
                                />
                            </div>
                        {/each}
                    </section>
                {/if}
                <div class="flex items-start gap-2">
                    <Checkbox
                        id="environment-approval"
                        bind:checked={approved}
                        disabled={p.started || submission.kind !== "idle"}
                    />
                    <Label for="environment-approval" class="leading-snug">
                        I approve these destinations, recording settings and
                        request allowance.
                    </Label>
                </div>
            {/if}
        {/if}

        <div
            class="sticky bottom-0 flex flex-wrap items-center gap-2 border-t bg-card pt-3 pb-1 shadow-[0_-6px_10px_#ffffff]"
        >
            {#if plan.resume}
                <Button
                    variant="outline"
                    onclick={() => openEnvironmentReport(studio, p.runId)}
                >
                    Back to saved report
                </Button>
            {:else}
                <ActionButton
                    variant="ghost"
                    size="icon"
                    aria-label="Refresh preview"
                    title="Refresh preview"
                    disabled={p.started}
                    action={() => recheckPreview(studio, p)}
                >
                    <RefreshCw />
                </ActionButton>
                <Button
                    variant="outline"
                    aria-label="Edit comparison"
                    disabled={p.started}
                    onclick={() => editPreview(studio, p)}
                >
                    Edit <span class="max-sm:hidden">comparison</span>
                </Button>
            {/if}
            {#if ready}
                <ActionButton
                    class="ml-auto"
                    disabled={!approved || p.started || p.needsReview}
                    action={run}
                >
                    {plan.resume?.retry_timeouts
                        ? "Retry timeouts"
                        : plan.resume
                          ? "Resume comparison"
                          : "Run comparison"}
                </ActionButton>
            {/if}
        </div>
    </div>
{/if}
