<!--
    @component
    "Workflow comparison": a comparison run's progress, results, request costs and
    request log. While the run is queued, running or stopping it is read again every
    second; interrupted reads are retried a few times and keep the last saved result.
    "Refresh report" opens it again with a fresh retry count.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { untrack } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Progress } from "#lib/components/ui/progress/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { labelStatus, short, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { openEnvironment, openWorkflowCosts } from "../open.ts";
    import EvaluationResults from "../workflow/evaluation-results.svelte";
    import { compareEnvironment, showEnvironmentPreview } from "./actions.ts";
    import Contracts from "./contracts.svelte";
    import Issues from "./issues.svelte";
    import Measurements from "./measurements.svelte";
    import {
        environmentLoadTest,
        environmentProtocol,
        environmentRunActive,
        environmentRunMessage,
        environmentRunState,
        stopLabel,
    } from "./messages.ts";
    import { reportPath, ReportView } from "./report-poll.svelte.ts";
    import Regrade from "./regrade.svelte";
    import { openReplyReview, reviewModels } from "./reply-review.ts";
    import RequestLog from "./request-log.svelte";
    import PromptSearch from "./prompt-search.svelte";
    import TaskEconomics from "./task-economics.svelte";
    import type { ComparisonPlan, ComparisonReport } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    let view = $state.raw<ReportView | null>(null);
    let results = $state<HTMLElement>();
    let revealedRun = $state("");

    // Refresh the report in place. Reopening the dialog loses the filter and
    // can load the report twice while the detail host replaces the old view.
    function refresh() {
        view?.dispose();
        const next = new ReportView(
            studio,
            detail.params?.id ?? "",
            detail.key,
        );
        view = next;
        void next.open();
    }

    $effect(() => {
        const opened = detail;
        if (opened) untrack(refresh);
        return () => view?.dispose();
    });

    const report = $derived(view?.report ?? null);
    const plan = $derived((report?.plan ?? {}) as ComparisonPlan);
    const spec = $derived(plan.spec ?? {});
    const concealScores = $derived(
        spec.blind_review &&
            revealedRun !== view?.id &&
            studio.workspace?.workspace_role !== "viewer" &&
            !detail.params?.missed &&
            !detail.params?.afterReview,
    );

    function reviewRequests() {
        const heading =
            results?.querySelector<HTMLElement>("[data-request-log]");
        heading?.scrollIntoView({ block: "start" });
        heading?.focus({ preventScroll: true });
    }

    async function download(id: string) {
        const saved = await studio.api(reportPath(id));
        studio.saveJson(saved, `workflow-report-${id}.json`);
    }

    async function reviewRemaining(r: ComparisonReport, retry = false) {
        const original = view;
        const env = r.plan?.environment_id;
        if (
            !original?.current() ||
            !env ||
            !(retry ? r.retryable_timeouts : r.continuation_available) ||
            original.id !== r.id
        )
            return;
        const preview = await studio.post<ComparisonPlan>(
            `/v1/environments/${encodeURIComponent(env)}/benchmark-plan`,
            {
                ...r.plan?.spec,
                resume_run_id: original.id,
                ...(retry ? { retry_timeouts: true } : {}),
            },
        );
        if (!original.current() || original !== view) return;
        if (
            preview.resume?.run_id !== original.id ||
            !!preview.resume.retry_timeouts !== retry ||
            preview.environment_id !== env
        )
            throw new Error("Refresh the original report before continuing.");
        showEnvironmentPreview(studio, env, preview);
    }

    function reviewAgain(r: ComparisonReport) {
        if (
            !view?.current() ||
            environmentRunActive(r) ||
            r.status === "incomplete"
        )
            return;
        compareEnvironment(
            studio,
            r.plan?.environment_id ?? "",
            r.plan?.spec ?? {},
        );
    }

    const casePending = (status: unknown) =>
        status === "pending" || status === "running";
</script>

{#if !view || (!report && !view.error)}
    <div class="flex flex-col gap-2" aria-busy="true">
        <span class="sr-only">Loading report…</span>
        <Skeleton class="h-6 w-40" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else if !report}
    <div class="flex flex-col gap-3">
        <Alert.Root variant="destructive">
            <Alert.Title>{view.error}</Alert.Title>
        </Alert.Root>
        <div>
            <Button variant="outline" onclick={refresh}>Refresh report</Button>
        </div>
    </div>
{:else if concealScores && (environmentRunActive(report) || reviewModels(report).length === 2)}
    {@const v = view}
    {@const r = report}
    {@const active = environmentRunActive(r)}
    <section class="flex flex-col gap-3 text-sm" aria-label="Blind review">
        <h3 class="font-medium">
            {active ? "Collecting replies" : "Ready to review"}
        </h3>
        <p role="status" class="text-muted-foreground">{v.status}</p>
        <p>
            Rate each pair before seeing the model scores. Redacted, expired or
            missing replies are skipped.
        </p>
        <div class="flex flex-wrap gap-2">
            {#if active}
                <ActionButton
                    variant="outline"
                    disabled={v.stopping || r.execution?.state === "stopping"}
                    action={() => v.stop()}
                >
                    {stopLabel(r)}
                </ActionButton>
                <Button variant="outline" onclick={refresh}>
                    Refresh report
                </Button>
            {:else}
                <Button onclick={() => openReplyReview(studio, r)}>
                    Review replies
                </Button>
            {/if}
            <Button variant="ghost" onclick={() => (revealedRun = v.id)}>
                Show report and scores
            </Button>
        </div>
    </section>
{:else}
    {@const v = view}
    {@const r = report}
    {@const id = v.id}
    {@const state = environmentRunState(r)}
    {@const active = environmentRunActive(r)}
    {@const load = environmentLoadTest(spec)}
    {@const finished = (r.summary ?? []).reduce(
        (n, s) => n + (s.completed_cases ?? 0),
        0,
    )}
    {@const planned = (plan.cases_per_model ?? 0) * (spec.models ?? []).length}
    {@const current = (r.cases ?? []).find((c) => casePending(c.status))}
    {@const accounting = r.request_accounting ?? {}}
    <div class="flex flex-col gap-4 text-sm">
        {#if detail.params?.missed}
            {@const endpoint = detail.params.missed}
            {@const missed = (r.cases ?? []).filter(
                (c) =>
                    c.model === endpoint &&
                    (c.phase ?? "measured") === "measured" &&
                    c.passed === false &&
                    c.status !== "model_request_failed_or_blocked" &&
                    !casePending(c.status),
            )}
            <section aria-label="Missed tasks" class="flex flex-col gap-2">
                <h3 class="font-medium break-all">
                    {missed.length} missed · {modelLabel(endpoint)}
                </h3>
                <ul class="max-h-48 divide-y overflow-auto text-xs">
                    {#each missed as task, index (index)}
                        <li class="flex justify-between gap-3 py-2">
                            <span class="font-mono" title={task.task_id}>
                                {short(task.task_id)}{#if load}
                                    · Round {task.repetition}{/if}
                            </span>
                            {labelStatus(task.status)}
                        </li>
                    {/each}
                </ul>
            </section>
        {/if}
        {#if plan.environment_id}
            {@const environmentId = plan.environment_id}
            <div>
                <Button
                    variant="link"
                    size="sm"
                    class="h-auto px-0"
                    onclick={() =>
                        openEnvironment(studio, { id: environmentId })}
                >
                    Back to workflow
                </Button>
            </div>
        {/if}
        <p
            role="status"
            aria-live="polite"
            class={cn(
                "text-xs text-muted-foreground",
                v.warning && "text-destructive",
            )}
            data-warning={v.warning ? "" : undefined}
        >
            {v.status}
        </p>
        <div
            role="group"
            aria-label="Comparison actions"
            class="flex flex-wrap gap-2"
        >
            {#if r.retryable_timeouts && !active}
                <ActionButton action={() => reviewRemaining(r, true)}>
                    Review {r.retryable_timeouts}
                    {r.retryable_timeouts === 1 ? "timeout" : "timeouts"}
                </ActionButton>
            {/if}
            {#if r.continuation_available && !active}
                <ActionButton action={() => reviewRemaining(r)}>
                    Review remaining tasks
                </ActionButton>
            {/if}
            {#if active}
                <ActionButton
                    variant="outline"
                    disabled={v.stopping || r.execution?.state === "stopping"}
                    action={() => v.stop()}
                >
                    {stopLabel(r)}
                </ActionButton>
            {/if}
            {#if studio.workspace?.workspace_role !== "viewer" && reviewModels(r).length >= 2}
                <Button onclick={() => openReplyReview(studio, r)}>
                    Review replies
                </Button>
            {/if}
            <Button variant="outline" onclick={refresh}>Refresh report</Button>
            <ActionButton variant="outline" action={() => download(id)}>
                Download report
            </ActionButton>
            <Button variant="outline" onclick={reviewRequests}>
                Review requests
            </Button>
            <Button
                variant="outline"
                onclick={() => openWorkflowCosts(studio, id)}
            >
                Cost plan
            </Button>
            {#if !active && r.status !== "incomplete"}
                <Button variant="outline" onclick={() => reviewAgain(r)}>
                    Review a new comparison
                </Button>
            {/if}
        </div>

        {#if r.resume?.retry_timeouts}
            <p class="text-xs text-muted-foreground">
                Approved {r.resume.remaining_requests} retries. The request log includes
                the original timeouts and any new charges. Latency includes both attempts
                and excludes approval time.
            </p>
        {/if}
        {#if r.resume?.unresolved_cases}
            <p role="status" class="text-sm">
                The worker skipped {r.resume.unresolved_cases} requests without confirmed
                outcomes. Affected scores remain incomplete.
            </p>
        {/if}
        <div bind:this={results} class="flex flex-col gap-4">
            <section
                aria-label="Progress"
                data-run-state={state}
                class="flex flex-col gap-3 rounded-lg border p-3"
            >
                <div class="flex flex-wrap gap-2">
                    <StatusBadge status={state} />
                    {#if plan.evidence_kind}
                        <StatusBadge status={plan.evidence_kind} />
                    {/if}
                </div>
                <h3 class="font-medium">{environmentRunMessage(r)}</h3>
                <dl class="grid gap-2 sm:grid-cols-3">
                    <div class="flex flex-col">
                        <dd class="text-base font-medium">
                            {finished}
                            <span class="text-muted-foreground">
                                / {planned}
                            </span>
                        </dd>
                        <dt class="text-xs text-muted-foreground">
                            {spec.prompt_search
                                ? "Original tasks finished"
                                : load
                                  ? "Trials finished"
                                  : "Tasks finished"}
                        </dt>
                    </div>
                    <div class="flex flex-col">
                        <dd class="text-base font-medium">
                            {r.responses_received ?? 0}
                            <span class="text-muted-foreground">
                                / up to {plan.maximum_model_requests}
                            </span>
                        </dd>
                        <dt class="text-xs text-muted-foreground">
                            Responses received
                        </dt>
                    </div>
                    <div class="flex flex-col">
                        <dd class="text-base font-medium">
                            {accounting.pending ?? 0}
                        </dd>
                        <dt class="text-xs text-muted-foreground">
                            Requests pending
                        </dt>
                    </div>
                </dl>
                <Progress
                    aria-label="Tasks finished"
                    max={Math.max(planned, 1)}
                    value={finished}
                />
                {#if current && active}
                    <p class="text-xs text-muted-foreground">
                        Current task: <strong title={current.model}>
                            {modelLabel(current.model)}
                        </strong>
                        ·
                        <span class="font-mono">{short(current.task_id)}</span>
                    </p>
                {/if}
                {#if r.execution?.started_at || r.execution?.finished_at}
                    <p class="text-xs text-muted-foreground">
                        {r.execution?.started_at
                            ? `Started ${timestamp(r.execution.started_at)}. `
                            : ""}{r.execution?.finished_at
                            ? `Finished ${timestamp(r.execution.finished_at)}.`
                            : ""}
                    </p>
                {/if}
            </section>

            <Issues
                issues={[
                    ...(r.execution?.issues ?? []),
                    ...(r.request_issues ?? []),
                ]}
                title={state === "completed"
                    ? "Request history"
                    : "Recorded stop reason"}
            />
            {#if spec.prompt_search}<PromptSearch {plan} report={r} />{/if}
            {#if !active && r.status === "completed" && spec.models && spec.models.length > 1 && r.comparison_metrics?.rows?.length}
                {#key v}
                    <TaskEconomics
                        {id}
                        models={spec.models}
                        target={spec.task_deadline_ms}
                        current={() => v.current()}
                    />
                {/key}
            {/if}
            <Measurements report={r} />
            {#if !active && state === "completed" && spec.split === "dev" && !spec.prompt_search && !spec.evaluation_policy_id && (spec.protocol === "direct_answer" || spec.protocol === "json_actions")}
                {#key v}
                    {#if Object.values(plan.capture_contracts ?? {}).some((c) => c.mode === "content" && c.fields?.includes("output"))}
                        <Regrade {id} current={() => v.current()} />
                    {:else if Object.keys(plan.capture_contracts ?? {}).length}
                        <p class="text-sm">
                            {Object.values(plan.capture_contracts ?? {}).every(
                                (c) => c.mode === "off",
                            )
                                ? "Capture was off. This run saved scores only."
                                : "This run did not record model answers."}
                            To change the grader, run the comparison again with approved
                            output capture.
                        </p>
                    {/if}
                {/key}
            {/if}
            <EvaluationResults report={r} />
            {#if spec.protocol !== "direct_answer"}<p
                    class="text-xs text-muted-foreground"
                >
                    Coverage gaps mean an action was outside the recorded path.
                    They do not show whether it would succeed in the live
                    system.
                </p>{/if}

            <section aria-label="Requests and cost" class="flex flex-col gap-2">
                <h3 class="font-medium">Requests and cost</h3>
                <KeyValues
                    entries={[
                        ["Reserved requests", accounting.reserved_attempts],
                        ["Unknown outcomes", accounting.unknown],
                        ["Failed requests", accounting.failed],
                        ["No reservation record", accounting.not_reserved],
                    ]}
                />
                <p class="text-xs text-muted-foreground">
                    Stopping does not release budget holds. Usage estimates are
                    not final provider charges. Review holds in Inference.
                </p>
            </section>
            <RequestLog report={r} />

            {#if r.cases?.length}
                <Table.Root aria-label="Task outcomes" data-stacked>
                    <Table.Header>
                        <Table.Row>
                            <Table.Head>Endpoint / task</Table.Head>
                            <Table.Head>Outcome</Table.Head>
                            <Table.Head>Tokens</Table.Head>
                            <Table.Head>Token estimate</Table.Head>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {#each r.cases as c, index (index)}
                            <Table.Row>
                                <Table.Cell data-wide>
                                    <span class="block" title={c.model}>
                                        {modelLabel(c.model)}
                                    </span>
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {short(c.task_id)}{spec.prompt_search
                                            ? " · " +
                                              (plan.batches?.find(
                                                  (b) => b.id === c.batch_id,
                                              )?.variant ?? "")
                                            : load
                                              ? ` · ${c.phase === "warmup" ? "Warm-up" : `Round ${c.repetition}`}`
                                              : ""}
                                    </small>
                                </Table.Cell>
                                <Table.Cell data-label="Outcome">
                                    {labelStatus(c.status)}
                                </Table.Cell>
                                <Table.Cell data-label="Tokens">
                                    {c.usage_complete && !casePending(c.status)
                                        ? c.tokens
                                        : "Unknown"}
                                </Table.Cell>
                                <Table.Cell data-label="Token estimate">
                                    {c.estimated_token_cost_usd === null ||
                                    c.estimated_token_cost_usd === undefined ||
                                    casePending(c.status)
                                        ? "Unknown"
                                        : `$${c.estimated_token_cost_usd}`}
                                </Table.Cell>
                            </Table.Row>
                        {/each}
                    </Table.Body>
                </Table.Root>
            {:else}
                <p class="text-muted-foreground">
                    {active
                        ? "No model response yet. Results appear here as the run progresses."
                        : "No model responses were recorded for this run."}
                </p>
            {/if}
            {#if !active}
                <RawDetails
                    value={r}
                    title="Results, approval and request IDs"
                />
            {/if}
        </div>

        <KeyValues
            entries={[
                ["Run ID", r.id],
                ["Partition", spec.split],
                ["Tool protocol", environmentProtocol(spec.protocol)],
            ]}
        />
        <Contracts {plan} />
        {#if r.meaning}
            <p class="text-xs text-muted-foreground">{r.meaning}</p>
        {/if}
    </div>
{/if}
