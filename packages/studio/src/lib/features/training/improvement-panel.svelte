<!--
    @component
    Review a bounded search on a saved draft. Show scores and a separate
    confirmation decision. No action in this view deploys or replaces a model.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import { ApiError } from "#lib/api/errors.ts";
    import TrialReview, { type Review, type Loss } from "./trial-review.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { labelStatus, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import FinalTestPanel from "./final-test-panel.svelte";
    import { acceleratorLabel } from "./gpu.ts";
    import type { DraftRecord } from "./drafts.ts";

    interface Option {
        draft_digest: string;
        trial_limit: number;
        step_limit: number;
        latest_run_id: string | null;
        runs?: {
            run_id: string;
            at: string;
            state: string;
            trials: number;
            min_accuracy_pct: number;
        }[];
        has_older_runs?: boolean;
        aws_preset?: {
            order_balance?: "v1";
            trials: number;
            patience: number;
            min_accuracy_pct: number;
            min_latency_reduction_pct?: number;
            max_p95_ms: number | null;
        };
    }
    interface OrderCoverage {
        single_example_grades: string;
        missing_confirmation_grades: string;
    }
    function grades(letters: string) {
        if (
            letters.length > 4 &&
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ".includes(letters)
        )
            return letters[0] + "–" + letters.at(-1);
        return letters.split("").join(", ");
    }
    interface Plan {
        order_balance?: "v1";
        order_coverage?: OrderCoverage;
        order_grades?: string;
        required_count?: number;
        draft_digest: string;
        run_id: string;
        aws?: {
            job_name: string;
            instance_type: string;
            hourly_usd?: string;
            region: string;
            hold_cents: number;
            runtime_seconds: number;
        } | null;
        method: string;
        search_count: number;
        confirmation_count: number;
        steps_per_trial: number;
        trials: number;
        timeout_seconds: number;
        patience: number;
        min_accuracy_pct: number;
        min_latency_reduction_pct?: number;
        max_p95_ms: number | null;
        metric: string;
        base_model_sha256: string;
        num_generations: number | null;
        max_rank: number;
    }
    interface Score {
        total: number;
        correct: number;
        p50_ms: number;
        p95_ms: number;
        elapsed_ms: number;
    }
    interface Run extends Review {
        order_coverage?: OrderCoverage;
        plan: Plan;
        state: "running" | "failed" | "timed_out" | "recommended" | "kept";
        stop: string | null;
        phase: string;
        billable_seconds?: number | null;
        estimated_compute_usd?: string;
        status_issue?: "aws_access_required" | "aws_unconfirmed";
        active_trial: number | null;
        recommended_trial: number | null;
        artifact_sha256: string | null;
        accuracy_gap?: {
            stage: "search" | "confirmation";
            trial: number;
            correct: number;
            total: number;
            required: number;
            short_by: number;
            unused_confirmation_cases: number;
        };
        history: {
            number: number;
            parent?: number | null;
            losses?: Loss[];
            score: Score | null;
            decision: string;
            regressions: number;
            settings: {
                learning_rate: number;
                lora_rank: number;
                kl_beta: number;
            } | null;
            policy_updates: number | null;
            contrast_intervals: number | null;
        }[];
        confirmation: {
            challenger: number;
            losses?: Loss[];
            baseline: Score;
            candidate: Score;
            required?: Score;
            decision: string;
            regressions: number;
        } | null;
    }

    let {
        draft,
        onAvailable,
    }: {
        draft: DraftRecord;
        onAvailable?: (digest: string) => void;
    } = $props();
    const studio = useStudio();
    let trialReview = $state<TrialReview>();
    const root = "/v1/improvements";
    const poll = "training.improvement";
    const statusUrl = (id: string) => root + "/" + id + "?explain=true";
    const needed = (count: number, percent: number) =>
        Math.ceil((count * percent) / 100);
    const epoch = studio.epoch;
    const viewer = $derived(studio.workspace?.workspace_role === "viewer");
    let mounted = false;
    const current = () => mounted && studio.connected && epoch === studio.epoch;
    let option = $state<Option>();
    let preview = $state<Plan>();
    let run = $state<Run>();
    const reviewed = $derived(preview ?? run?.plan);
    const coverage = $derived(
        preview ? preview.order_coverage : run?.order_coverage,
    );
    let orderBalance = $state(false);
    let trials = $state(3);
    let minimum = $state<number | undefined>();
    let ceiling = $state<number | undefined>();
    let reduction = $state<number | undefined>();
    let problem = $state("");
    let loadError = $state("");
    let loading = $state(true);
    let reviewing = $state(false);
    let testing = $state(false);
    let opening = $state(false);
    let uncertain = $state("");
    let starting = $state(false);
    const archived = $derived(
        !!run &&
            !!option?.latest_run_id &&
            option.latest_run_id !== run.plan.run_id,
    );
    const previous = $derived(
        option?.runs?.filter((item) => item.run_id !== option?.latest_run_id) ??
            [],
    );

    async function readRun(id: string) {
        const result = await studio.api<Run>(statusUrl(id));
        if (
            result.plan.run_id !== id ||
            result.plan.draft_digest !== draft.digest
        )
            throw new Error("The saved run does not match this draft.");
        return result;
    }

    async function reopen(id: string) {
        if (
            !current() ||
            opening ||
            testing ||
            reviewing ||
            starting ||
            preview ||
            !id
        )
            return;
        opening = true;
        try {
            const result = await readRun(id);
            if (!current()) return;
            if (uncertain === id && option) option.latest_run_id = id;
            follow(result);
        } catch {
            if (current())
                problem = uncertain
                    ? "Could not confirm the submission. Check this run again before starting another job."
                    : "Could not open that run. Try again.";
        } finally {
            opening = false;
        }
    }

    function follow(result: Run) {
        if (!current() || result.plan.draft_digest !== draft.digest) return;
        studio.polls.stop(poll);
        run = result;
        uncertain = "";
        problem = "";
        preview = undefined;
        if (result.state !== "running") return;
        studio.polls.start(poll, {
            scope: "detail",
            delay: result.status_issue ? 15000 : 1200,
            run: async (tick) => {
                if (!current() || !tick.active) return null;
                try {
                    const next = await readRun(result.plan.run_id);
                    if (!current() || !tick.active) return null;
                    run = next;
                    problem = "";
                    if (next.status_issue) return 15000;
                    return next.state === "running" ? 2000 : null;
                } catch {
                    if (current() && tick.active)
                        problem = "Updates paused. Retrying…";
                    return 4000;
                }
            },
        });
    }

    async function load() {
        loading = true;
        option = undefined;
        loadError = "";
        try {
            const catalog = await studio.api<{ items: Option[] }>(
                root +
                    "?draft_id=" +
                    encodeURIComponent(draft.id) +
                    "&history=true",
            );
            const item = catalog.items?.find(
                (i) => i.draft_digest === draft.digest,
            );
            if (!current() || !item) return;
            option = item;
            onAvailable?.(draft.digest);
            orderBalance = item.aws_preset?.order_balance === "v1";
            trials = item.aws_preset?.trials ?? Math.min(3, item.trial_limit);
            minimum = item.aws_preset?.min_accuracy_pct;
            reduction = item.aws_preset?.min_latency_reduction_pct;
            ceiling = item.aws_preset?.max_p95_ms ?? undefined;
            if (item.latest_run_id) follow(await readRun(item.latest_run_id));
        } catch {
            if (current())
                loadError = option
                    ? "Could not load the last Auto improve run."
                    : "Could not check Auto improve availability.";
        } finally {
            if (current()) loading = false;
        }
    }

    onMount(() => {
        mounted = true;
        void load();
        return () => {
            mounted = false;
            studio.polls.stop(poll);
        };
    });

    function request() {
        return {
            draft_id: draft.id,
            draft_digest: draft.digest,
            trials,
            ...(orderBalance ? { order_balance: "v1" } : {}),
            patience: option?.aws_preset?.patience ?? Math.min(3, trials),
            min_accuracy_pct: minimum ?? 0,
            max_p95_ms: ceiling ?? null,
            ...(reduction == null
                ? {}
                : { min_latency_reduction_pct: reduction }),
        };
    }

    async function review() {
        if (viewer || !current() || opening || archived || uncertain) return;
        reviewing = true;
        try {
            const url =
                root + "/preview" + (orderBalance ? "?coverage=true" : "");
            const plan = await studio.post<Plan>(url, request());
            if (!current()) return;
            preview = plan;
            problem = "";
        } finally {
            reviewing = false;
        }
    }

    async function start() {
        if (
            viewer ||
            !current() ||
            starting ||
            opening ||
            archived ||
            uncertain ||
            !preview ||
            preview.draft_digest !== draft.digest
        )
            return;
        const id = preview.run_id;
        starting = true;
        try {
            const result = await studio.post<Run>(root + "?explain=true", {
                request: request(),
                approved_run_id: id,
                ...(preview.aws
                    ? { approved_hold_cents: preview.aws.hold_cents }
                    : {}),
            });
            if (!current()) return;
            if (
                result.plan.run_id !== id ||
                result.plan.draft_digest !== draft.digest
            )
                throw new Error("Unexpected run.");
            if (option) option.latest_run_id = id;
            follow(result);
        } catch (error) {
            if (!current()) return;
            if (error instanceof ApiError && error.notAccepted) throw error;
            // A lost response after a paid submission is never a reason to POST again.
            preview = undefined;
            run = undefined;
            uncertain = id;
        } finally {
            starting = false;
        }
        if (uncertain === id) await reopen(id);
    }

    const valid = $derived(
        Number.isInteger(trials) &&
            trials >= 2 &&
            trials <= (option?.trial_limit ?? 0) &&
            (minimum == null ||
                (Number.isInteger(minimum) &&
                    minimum >= 0 &&
                    minimum <= 100)) &&
            (reduction == null ||
                (Number.isInteger(reduction) &&
                    reduction >= 1 &&
                    reduction <= 99)) &&
            (ceiling == null ||
                (Number.isInteger(ceiling) &&
                    ceiling >= 1 &&
                    ceiling <= 3600000)),
    );
    const fraction = (s: Pick<Score, "correct" | "total">) =>
        s.correct + "/" + s.total;
    const awsPhases: Record<string, string> = {
        checking: "Checking AWS submission",
        queued: "Waiting for AWS",
        pending: "Waiting for an instance",
        starting: "Starting the instance",
        downloading: "Downloading training inputs",
        training: "Running training and evaluation",
        uploading: "Saving results to S3",
        restarting: "Restarting the instance",
        stopping: "Stopping the job",
    };
    const labels: Record<string, string> = {
        no_reward_signal: "No reward signal",
        regression: "Lost cases",
        required_miss: "A required check failed.",
        no_gain: "No gain",
        too_slow: "Above p95 limit",
        below_target: "Below minimum accuracy",
        improved: "Improved",
        baseline: "Baseline",
        model_error: "Check the model, context limit and training runtime.",
        source_changed: "The source or profile changed. Review the draft.",
        worker_error: "Check the local training worker.",
        timeout: "Time limit reached.",
        perfect: "All search cases passed",
        patience: "No further gains",
        trial_limit: "Trial limit reached",
        exhausted: "Settings exhausted",
    };
</script>

{#if loadError}
    <div
        role="alert"
        class="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-3 text-sm"
    >
        {loadError}
        <ActionButton action={load} size="sm" variant="outline">
            Retry Auto improve
        </ActionButton>
    </div>
{:else if option && !loading}
    <section
        class="flex flex-col gap-3 rounded-lg border p-4 text-sm"
        aria-label="Auto improve"
    >
        <div class="flex items-center gap-2">
            <h3 class="mr-auto font-medium">Auto improve</h3>
            <Badge variant="secondary">
                {option.aws_preset ? "AWS SageMaker" : "Local worker"}
            </Badge>
        </div>
        {#if option.latest_run_id && previous.length && run && !preview}
            <label class="flex min-w-0 flex-col gap-1 text-xs">
                Run history
                <select
                    class="h-9 w-full max-w-full min-w-0 rounded-md border bg-background px-2"
                    disabled={opening ||
                        testing ||
                        reviewing ||
                        starting ||
                        run.state === "running"}
                    value={run.plan.run_id}
                    onchange={(e) => {
                        const choice = e.currentTarget.value;
                        e.currentTarget.value = run?.plan.run_id ?? "";
                        void reopen(choice);
                    }}
                >
                    <option value={option.latest_run_id}>Latest run</option>
                    {#each previous as item (item.run_id)}
                        <option value={item.run_id}>
                            {new Date(item.at).toLocaleString()} · {item.trials} trials
                            · {item.min_accuracy_pct}% target · {short(
                                item.run_id,
                            )}
                        </option>
                    {/each}
                </select>
                {#if option.has_older_runs}Showing the 30 most recent runs for
                    this revision.{/if}
            </label>
        {/if}
        {#if uncertain}
            <div class="space-y-2" role="status">
                <p>Submission unconfirmed. Charges may continue.</p>
                <ActionButton
                    size="sm"
                    variant="outline"
                    disabled={opening}
                    action={() => reopen(uncertain)}
                >
                    Check original run
                </ActionButton>
            </div>
        {/if}
        {#if reviewed?.order_balance || option.aws_preset?.order_balance}
            <p class="text-xs text-muted-foreground">
                Order balance · Stock − Reserved − Order. Training, scoring and
                inference use the same calculation.
            </p>
        {/if}
        {#if reviewed?.order_balance}
            <p class="text-xs font-medium">
                {#if reviewed.order_grades}
                    Training covers QA {grades(reviewed.order_grades)}.
                    {#if reviewed.order_grades.length < 26}
                        Other grades require manual review.
                    {/if}
                {:else}
                    QA coverage was not recorded. Rebuild before serving.
                {/if}
            </p>
            {#if coverage && (coverage.single_example_grades || coverage.missing_confirmation_grades)}
                <div
                    class="rounded-md border bg-muted/40 px-3 py-2 text-xs"
                    role="note"
                    aria-label="QA coverage"
                >
                    {#if coverage.single_example_grades}
                        <p>
                            Only one training example per grade · {grades(
                                coverage.single_example_grades,
                            )}
                        </p>
                    {/if}
                    {#if coverage.missing_confirmation_grades}
                        <p class="font-medium">
                            Missing from confirmation · {grades(
                                coverage.missing_confirmation_grades,
                            )}
                        </p>
                        <p class="mt-1 text-muted-foreground">
                            Check these grades on separate orders before use.
                        </p>
                    {/if}
                </div>
            {:else if !coverage && reviewed.order_grades && (preview || run?.phase === "finished")}
                <p class="text-xs">
                    QA coverage for confirmation is unavailable. Check grades
                    before use.
                </p>
            {/if}
        {/if}
        {#if run && !preview}
            {#if run.plan.required_count && !run.confirmation?.required}
                <p class="text-xs font-medium">
                    Required checks · {run.plan.required_count}
                    {#if run.state === "running"}
                        · Every case must pass at confirmation
                    {:else}
                        · Not scored
                    {/if}
                </p>
            {/if}
            <div aria-live="polite">
                {#if run.status_issue === "aws_unconfirmed"}
                    <strong>AWS has not confirmed this job</strong>
                    <p class="mt-1 text-xs">
                        Last update · {awsPhases[run.phase] ??
                            labelStatus(run.phase)}. Studio will check the same
                        job again. Charges may continue.
                    </p>
                {:else if run.status_issue === "aws_access_required"}
                    <strong>AWS updates paused</strong>
                    <p class="text-xs text-muted-foreground">
                        Last update · {awsPhases[run.phase] ??
                            labelStatus(run.phase)}
                    </p>
                    <p class="mt-1 text-xs">
                        Restore AWS access on the operator host. Studio will
                        check this job again automatically. Charges may
                        continue.
                    </p>
                {:else if run.state === "running"}
                    {run.plan.aws
                        ? (awsPhases[run.phase] ?? labelStatus(run.phase))
                        : labelStatus(run.phase)}{run.active_trial
                        ? " · Trial " +
                          run.active_trial +
                          " of " +
                          run.plan.trials
                        : ""}
                {:else if run.state === "recommended"}
                    <strong>
                        Trial {run.recommended_trial} passed confirmation
                    </strong>
                    <p class="text-xs text-muted-foreground">
                        Ready for review. Your current model is unchanged.
                    </p>
                {:else if run.state === "kept"}
                    <strong>Kept the baseline</strong>
                    {#if run.accuracy_gap}
                        {@const gap = run.accuracy_gap}
                        {@const percent = (100 * gap.correct) / gap.total}
                        <div class="my-2 flex flex-col gap-1.5">
                            <div
                                class="flex flex-wrap items-baseline justify-between gap-x-3 text-xs tabular-nums"
                            >
                                <span>
                                    Trial {gap.trial} · {gap.stage === "search"
                                        ? "Search"
                                        : "Confirmation"} ·
                                    {fraction(gap)} correct
                                </span>
                                <span class="text-muted-foreground">
                                    {run.plan.min_accuracy_pct}% target
                                </span>
                            </div>
                            <div
                                aria-hidden="true"
                                class="relative h-1.5 rounded-full bg-muted"
                            >
                                <div
                                    class="h-full rounded-full bg-primary"
                                    style:width={percent + "%"}
                                ></div>
                                <span
                                    class="absolute -top-0.5 h-2.5 w-0.5 -translate-x-full rounded-full bg-foreground"
                                    style:left={run.plan.min_accuracy_pct + "%"}
                                ></span>
                            </div>
                            <p>
                                <strong class="whitespace-nowrap">
                                    {gap.short_by} more
                                </strong>
                                correct {gap.short_by === 1
                                    ? "answer"
                                    : "answers"} needed ({gap.required}/{gap.total}).
                            </p>
                        </div>
                        {#if gap.stage === "search"}
                            <p class="text-xs text-muted-foreground">
                                Confirmation skipped · {gap.unused_confirmation_cases}
                                {gap.unused_confirmation_cases === 1
                                    ? "case"
                                    : "cases"} reserved.
                            </p>
                        {/if}
                    {:else}
                        <p class="text-xs text-muted-foreground">
                            {labels[
                                run.confirmation?.decision ?? run.stop ?? ""
                            ]}
                        </p>
                    {/if}
                {:else}
                    Run stopped. {run.plan.aws && run.stop === "worker_error"
                        ? "Check the job in SageMaker before retrying."
                        : labels[run.stop ?? ""]}
                {/if}
            </div>
            {#if run.plan.aws}
                <p
                    class="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground"
                >
                    <span>
                        {acceleratorLabel(run.plan.aws.instance_type)} · {run
                            .plan.aws.region}
                    </span>
                    {#if run.plan.aws.hourly_usd}
                        <span>${Number(run.plan.aws.hourly_usd)}/hour</span>
                    {/if}
                    {#if run.state === "running"}
                        <span>
                            ${(run.plan.aws.hold_cents / 100).toFixed(2)} budget hold
                        </span>
                    {/if}
                    {#if run.billable_seconds != null}
                        <span class="whitespace-nowrap">
                            {run.billable_seconds} billable seconds
                        </span>
                    {/if}
                    {#if run.estimated_compute_usd != null}
                        <span class="font-medium text-foreground">
                            ${Number(run.estimated_compute_usd).toFixed(4)} estimated
                            compute
                        </span>
                    {/if}
                    <span class="break-all">{run.plan.aws.job_name}</span>
                </p>
            {/if}
            {#if (run.plan.min_accuracy_pct && !run.accuracy_gap) || run.plan.max_p95_ms || run.plan.min_latency_reduction_pct}
                <p class="text-xs text-muted-foreground">
                    Run limits{#if run.plan.min_accuracy_pct && !run.accuracy_gap}
                        · Accuracy ≥ {run.plan
                            .min_accuracy_pct}%{/if}{#if run.plan.max_p95_ms}
                        · p95 ≤ {run.plan.max_p95_ms} ms{/if}
                    {#if run.plan.min_latency_reduction_pct}
                        · On a tie, cut p95 and total time by ≥ {run.plan
                            .min_latency_reduction_pct}%
                    {/if}
                </p>
            {/if}
            {#if run.history.length}
                <Table.Root>
                    <Table.Header>
                        <Table.Row>
                            <Table.Head>Trial</Table.Head>
                            <Table.Head>Correct</Table.Head>
                            <Table.Head>p50 / p95</Table.Head>
                            {#if run.plan.min_latency_reduction_pct}
                                <Table.Head>Total ms</Table.Head>
                            {/if}
                            <Table.Head>Result</Table.Head>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {#each run.history as t (t.number)}
                            <Table.Row>
                                <Table.Cell>{t.number || "Base"}</Table.Cell>
                                <Table.Cell>
                                    {#if t.score}
                                        {@const pct =
                                            (100 * t.score.correct) /
                                            t.score.total}
                                        {@const correct = fraction(t.score)}
                                        {#snippet bar()}
                                            {correct}
                                            <span
                                                class="mt-1 block h-1 w-full min-w-12 overflow-hidden rounded bg-muted"
                                                aria-hidden="true"
                                            >
                                                <span
                                                    class="block h-full rounded"
                                                    class:bg-primary={!t.regressions}
                                                    class:bg-destructive={!!t.regressions}
                                                    style:width={pct + "%"}
                                                ></span>
                                            </span>
                                        {/snippet}
                                        {#if t.regressions}
                                            <button
                                                type="button"
                                                class="w-full cursor-pointer rounded py-1 text-left text-primary underline underline-offset-2"
                                                aria-label={"Inspect trial " +
                                                    t.number +
                                                    ", " +
                                                    fraction(t.score) +
                                                    " correct"}
                                                onclick={() =>
                                                    trialReview?.reveal(
                                                        "search",
                                                        t.number,
                                                    )}
                                            >
                                                {@render bar()}
                                            </button>
                                        {:else}
                                            {@render bar()}
                                        {/if}
                                    {:else}
                                        —
                                    {/if}
                                </Table.Cell>
                                <Table.Cell>
                                    {t.score
                                        ? t.score.p50_ms.toFixed(1) +
                                          " / " +
                                          t.score.p95_ms.toFixed(1) +
                                          " ms"
                                        : "—"}
                                </Table.Cell>
                                {#if run.plan.min_latency_reduction_pct}
                                    <Table.Cell>
                                        {t.score
                                            ? t.score.elapsed_ms.toFixed(1)
                                            : "—"}
                                    </Table.Cell>
                                {/if}
                                <Table.Cell>
                                    {labels[t.decision]}{t.regressions
                                        ? " · " + t.regressions
                                        : ""}
                                </Table.Cell>
                            </Table.Row>
                        {/each}
                    </Table.Body>
                </Table.Root>
            {/if}
            {#if run.confirmation}
                <p class="rounded-md bg-muted px-3 py-2 text-xs">
                    Confirmation · {fraction(run.confirmation.baseline)} → {fraction(
                        run.confirmation.candidate,
                    )} correct
                    {#if run.plan.min_latency_reduction_pct && run.confirmation.baseline.correct === run.confirmation.candidate.correct}
                        · p95 {run.confirmation.baseline.p95_ms.toFixed(1)} → {run.confirmation.candidate.p95_ms.toFixed(
                            1,
                        )} ms · Total {run.confirmation.baseline.elapsed_ms.toFixed(
                            1,
                        )} → {run.confirmation.candidate.elapsed_ms.toFixed(1)} ms
                    {/if}
                    {#if run.confirmation.regressions}
                        {@const challenger = run.confirmation.challenger}
                        ·
                        <button
                            type="button"
                            class="cursor-pointer text-primary underline underline-offset-2"
                            aria-label="Inspect confirmation losses"
                            onclick={() =>
                                trialReview?.reveal("confirmation", challenger)}
                        >
                            {run.confirmation.regressions} lost
                        </button>{/if}
                </p>
                {#if run.confirmation.required}
                    {@const score = run.confirmation.required}
                    <p class="text-xs font-medium">
                        Required checks · {fraction(score)} passed
                        {#if score.correct !== score.total}
                            · Review these cases before trying again.
                        {/if}
                    </p>
                {/if}
            {/if}
            {#key run.plan.run_id}
                <TrialReview {run} bind:this={trialReview} />
            {/key}
            {#if !archived && !opening && run.state === "recommended" && run.artifact_sha256 && !run.plan.aws && run.plan.method !== "reward"}
                {#key run.plan.run_id}
                    <FinalTestPanel
                        runId={run.plan.run_id}
                        artifact={run.artifact_sha256}
                        {viewer}
                        bind:locked={testing}
                    />
                {/key}
            {/if}
            <details class="text-xs text-muted-foreground">
                <summary class="cursor-pointer">Settings and evidence</summary>
                <div class="mt-2 space-y-1 break-words">
                    <p>
                        Development cases · {labelStatus(run.plan.metric)} · Latency
                        excludes model loading.
                    </p>
                    {#each run.history as t (t.number)}
                        {#if t.settings}
                            <p>
                                Trial {t.number} · Rate {t.settings
                                    .learning_rate} · Rank {t.settings
                                    .lora_rank}
                                {#if run.plan.num_generations}
                                    · KL {t.settings.kl_beta}{/if}
                                {#if t.policy_updates != null}
                                    · {t.policy_updates} policy updates{/if}
                                {#if t.contrast_intervals != null}
                                    · {t.contrast_intervals} intervals with reward
                                    contrast{/if}
                            </p>
                        {/if}
                    {/each}
                    <p class="break-all">Run · {run.plan.run_id}</p>
                    {#if run.artifact_sha256}<p class="break-all">
                            Checkpoint SHA-256 · {run.artifact_sha256}
                        </p>{/if}
                </div>
            </details>
        {/if}
        {#if problem}<p role="alert" class="text-destructive">{problem}</p>{/if}
        {#if archived}
            <p class="text-xs text-muted-foreground">
                Viewing a previous run. Return to the latest run to review new
                trials.
            </p>
        {:else if viewer}
            <p class="text-xs text-muted-foreground">
                Ask a workspace operator to start trials.
            </p>
        {:else if !opening && !uncertain && run?.state !== "running" && !(run?.plan.aws && option.aws_preset)}
            {#if preview}
                {#if preview.aws}
                    <p class="font-medium">
                        1 × {acceleratorLabel(preview.aws.instance_type)} · {preview
                            .aws.instance_type} · {preview.aws.region} · ${(
                            preview.aws.hold_cents / 100
                        ).toFixed(2)} budget hold
                    </p>
                    <p class="text-xs text-muted-foreground">
                        One isolated training job · {preview.aws
                            .runtime_seconds} s AWS limit · Synthetic data only
                        {#if preview.aws.hourly_usd}
                            · ${Number(preview.aws.hourly_usd)}/hour
                        {/if}
                    </p>
                {/if}
                <p>
                    Up to {preview.trials} trials × {preview.steps_per_trial} steps
                    · {preview.timeout_seconds} s limit
                </p>
                <p class="text-xs text-muted-foreground">
                    {preview.search_count} search cases · {preview.confirmation_count}
                    separate confirmation cases · Final test reserved
                </p>
                {#if preview.required_count}
                    <p class="text-xs font-medium">
                        Required checks · {preview.required_count} · Every case must
                        pass at confirmation
                    </p>
                {/if}
                <p class="text-xs text-muted-foreground">
                    Model {short(preview.base_model_sha256)} · Rank up to {preview.max_rank}
                    {#if preview.num_generations}
                        · {preview.num_generations} rollouts per group{/if}
                    {#if preview.min_accuracy_pct}
                        · Accuracy ≥ {preview.min_accuracy_pct}% ({needed(
                            preview.search_count,
                            preview.min_accuracy_pct,
                        )}/{preview.search_count} in search,
                        {needed(
                            preview.confirmation_count,
                            preview.min_accuracy_pct,
                        )}/{preview.confirmation_count} in confirmation){/if}
                    {#if preview.max_p95_ms}
                        · p95 ≤ {preview.max_p95_ms} ms{/if}
                    {#if preview.min_latency_reduction_pct}
                        · On a tie, cut p95 and total time by ≥ {preview.min_latency_reduction_pct}%
                        with no lost cases
                    {/if}
                </p>
                <div class="flex items-center gap-2">
                    <ActionButton
                        size="sm"
                        action={start}
                        disabled={starting ||
                            preview.run_id === run?.plan.run_id}
                    >
                        {preview.aws ? "Start paid AWS trials" : "Start trials"}
                    </ActionButton>
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={starting}
                        onclick={() => (preview = undefined)}
                    >
                        {preview.aws ? "Back" : "Edit limits"}
                    </Button>
                    {#if preview.run_id === run?.plan.run_id}<span
                            class="text-xs"
                        >
                            Already run
                        </span>{/if}
                </div>
            {:else if (draft.spec.max_steps ?? 0) > option.step_limit}
                <p>
                    Reduce the draft to {option.step_limit} steps or fewer to run
                    here.
                </p>
            {:else}
                <p class="text-xs text-muted-foreground">
                    Try LoRA settings. Keep a candidate only if it solves more
                    cases without losing a previous success.
                    {#if draft.spec.method === "reward"}Trial 1 sets the reward
                        baseline.{/if}
                </p>
                {#if !option.aws_preset && draft.spec.method === "sft" && draft.spec.source?.kind === "datasets"}
                    <label class="flex items-center gap-2 text-xs">
                        <input
                            type="checkbox"
                            bind:checked={orderBalance}
                            disabled={reviewing}
                        />
                        Add order balance (Stock − Reserved − Order). Requires QA
                        and exact match scoring.
                    </label>
                {/if}
                <div class="flex flex-wrap items-end gap-3">
                    {#if option.aws_preset}
                        <p class="text-xs text-muted-foreground">
                            One AWS job · {trials} trials · Review cost before starting
                        </p>
                    {:else}
                        <label class="flex flex-col gap-1 text-xs">
                            Trials
                            <input
                                type="number"
                                class="h-8 w-20 rounded-md border bg-background px-2"
                                min={2}
                                max={option.trial_limit}
                                bind:value={trials}
                                disabled={reviewing}
                            />
                        </label>
                        <label class="flex flex-col gap-1 text-xs">
                            Min. accuracy (%)
                            <input
                                type="number"
                                class="h-8 w-28 rounded-md border bg-background px-2"
                                min={0}
                                max={100}
                                placeholder="Optional"
                                bind:value={minimum}
                                disabled={reviewing}
                            />
                        </label>
                        <label class="flex flex-col gap-1 text-xs">
                            p95 limit (ms)
                            <input
                                type="number"
                                class="h-8 w-28 rounded-md border bg-background px-2"
                                min={1}
                                max={3600000}
                                placeholder="Optional"
                                bind:value={ceiling}
                                disabled={reviewing}
                            />
                        </label>
                        <label class="flex flex-col gap-1 text-xs">
                            Time reduction on a tie (%)
                            <input
                                type="number"
                                class="h-8 w-28 rounded-md border bg-background px-2"
                                min={1}
                                max={99}
                                placeholder="Optional"
                                bind:value={reduction}
                                disabled={reviewing}
                            />
                        </label>
                    {/if}
                    <ActionButton
                        size="sm"
                        variant="outline"
                        action={review}
                        disabled={!valid || testing}
                    >
                        Review trials
                    </ActionButton>
                </div>
            {/if}
        {/if}
    </section>
{/if}
