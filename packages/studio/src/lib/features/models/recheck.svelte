<script lang="ts">
    import type { EvaluationSettings } from "./comparison.ts";
    import type { CheckLimit } from "./checkpoint-plan.ts";
    import { onDestroy, onMount } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        submitManagedRun,
        sessionDuration,
        managedMoney,
        managedMicros,
    } from "#lib/features/training/managed.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import {
        displayAccount,
        sameServingOwner,
        type CustomerCompute,
    } from "#lib/features/training/customer-compute.ts";
    import { ApiError } from "#lib/api/errors.ts";
    import { sessionPrices } from "#lib/features/training/session-pricing.ts";
    import SessionPricing from "#lib/features/training/session-pricing.svelte";
    import type { SessionCosts } from "#lib/features/training/types.ts";
    import { modelChoice } from "./identity.ts";
    import { recoveredGrade } from "./session.ts";
    import { canCheckPrivateExport, canServeTrainedModel } from "./status.ts";
    import { sha256 } from "#lib/features/training/files.ts";
    import type { TrainedModel } from "./types.ts";

    import LaunchBlockers from "#lib/features/training/launch-blockers.svelte";
    import {
        shorterEvaluation,
        validReview,
        type EvaluationReview,
    } from "./evaluation-budget.ts";

    import {
        validMatchQuote,
        type MatchedQuote,
        type MatchedTest,
        type PairLimit,
    } from "./matched-test.ts";
    type Target = "base" | "checkpoint";
    type Quote = SessionCosts &
        MatchedQuote &
        EvaluationReview & {
            customer_compute?: CustomerCompute;
            profile_sha256?: string;
            source_profile_sha256?: string;
            evaluation_floor_seconds?: number;
            original_startup_ms?: number;
            execution?: string;
            run_id: string;
            target: Target;
            artifact_sha256: string;
            base_sha256: string;
            checkpoint_sha256: string;
            test_sha256: string;
            serving_requests: number;
            cleanup_seconds: number;
            max_samples: number;
            metric?: string;
            first_evaluation?: boolean;
            previous_grade?: string;
            previous_attempt?: string | null;
        };
    let {
        model,
        scored,
        reviewOnOpen = false,
        handoff,
        pair,
    }: {
        model: TrainedModel;
        scored: boolean;
        reviewOnOpen?: boolean;
        handoff?: { seconds: number; fingerprint: string; close: () => void };
        pair?: {
            qualifier?: string;
            side: "Baseline" | "Candidate";
            plan?: CheckLimit & {
                profile: string;
                evaluation: string;
                settings: EvaluationSettings;
            };
            match?: {
                peer: string;
                test: MatchedTest;
                inputLimit?: number;
                remaining: number;
                estimate?: {
                    profile: string;
                    previous: string | null;
                    limit: PairLimit;
                };
                started: (id: string) => void;
            };
            close: () => void;
        };
    } = $props();
    const studio = useStudio();
    const epoch = studio.epoch;
    const detail = studio.detail?.key;
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    const current = () =>
        alive &&
        studio.connected &&
        studio.epoch === epoch &&
        studio.detail?.key === detail;
    const catalog = $derived(studio.managed.catalog);
    const available = $derived(catalog?.evaluation_only);
    const role = $derived(studio.workspace?.workspace_role);
    const canEvaluate = $derived(
        role === "admin" ||
            role === "operator" ||
            (role === undefined && !model.first_evaluation && !studio.session),
    );
    const match = $derived(pair?.match);
    // Pair progress is refreshed after cleanup. Inventory can still point at
    // the previous attempt. A fresh quote checks the current session again.
    const session = $derived(
        match ? undefined : (model.serving_session ?? model.serving.session_id),
    );
    const first = $derived(
        canCheckPrivateExport(model, catalog)
            ? model.first_evaluation
            : undefined,
    );
    const path = $derived(`/v1/managed-runs/${model.id}/recheck`);
    let busy = $state(false);
    let error = $state("");
    let quote = $state<Quote | null>(null);
    let expired = $state("");
    const defaultSeconds = $derived(
        Math.min(900, catalog?.time_limits?.serving_seconds || 86400),
    );
    const name = (t: Target) => (t === "base" ? "base model" : "checkpoint");

    onMount(() => {
        // A user selected a comparison side or requested a fresh estimate.
        // A direct run link never approves a job or skips the current model checks.
        if (
            (pair || (first && (handoff || reviewOnOpen))) &&
            available?.checkpoint &&
            !studio.managed.pending
        )
            void review(
                "checkpoint",
                undefined,
                match?.estimate?.limit.seconds ??
                    pair?.plan?.seconds ??
                    handoff?.seconds,
            );
    });

    function shorterWindow(q: Quote) {
        const floor = q.evaluation_floor_seconds;
        const startup = q.original_startup_ms;
        if (
            !q.source_profile_sha256 ||
            !floor ||
            !Number.isSafeInteger(floor) ||
            floor < 60 ||
            !startup ||
            !Number.isFinite(startup) ||
            startup <= 0 ||
            startup > floor * 1000
        )
            return;
        // Let the operator price a smaller hold. Always request a fresh
        // estimate and leave at least two minutes beyond the previous check.
        const seconds = (Math.ceil(floor / 60) + 2) * 60;
        if (seconds < q.serving_seconds) return seconds;
    }

    async function review(
        target: Target,
        previous?: Quote,
        seconds = previous?.serving_seconds ?? defaultSeconds,
    ) {
        if (
            !current() ||
            !canEvaluate ||
            busy ||
            (previous && previous !== quote)
        )
            return;
        if (model.first_evaluation && (!first || target !== "checkpoint"))
            return;
        if (previous && !sameServingOwner(catalog, previous)) {
            quote = null;
            error = "The compute account changed. Reopen this model.";
            return;
        }
        const pin = catalog?.compute?.profile_sha256;
        expired = "";
        busy = true;
        quote = null;
        error = "";
        try {
            const q = await studio.api<Quote>(
                `${path}?target=${target}&serving_seconds=${seconds}&include_blocked=true${match ? "&match_with=" + match.peer : ""}`,
                pin ? { headers: { "X-Faraday-Profile-SHA256": pin } } : {},
            );
            if (!current()) return;
            const valid = (s: string) => /^[0-9a-f]{64}$/.test(s);
            if (
                q?.run_id !== model.id ||
                !sameServingOwner(catalog, q) ||
                pin !== catalog?.compute?.profile_sha256 ||
                (pin &&
                    (catalog?.customer_compute || q.gpu_rates) &&
                    pin !== q.profile_sha256) ||
                (q.source_profile_sha256 !== undefined &&
                    (!valid(q.source_profile_sha256) ||
                        !pin ||
                        !valid(pin) ||
                        q.profile_sha256 !== pin ||
                        q.source_profile_sha256 === pin ||
                        q.customer_compute ||
                        q.first_evaluation ||
                        catalog?.execution !== "aws-sagemaker" ||
                        model.source.evidence_kind !== "synthetic" ||
                        (model.phase !== "stopped" &&
                            !(match && recoveredGrade(model))) ||
                        target !== "checkpoint")) ||
                q.target !== target ||
                q.serving_seconds !== seconds ||
                q.serving_requests !== 0 ||
                !valid(q.base_sha256) ||
                q.base_sha256 !== model.base_sha256 ||
                !valid(q.checkpoint_sha256) ||
                q.checkpoint_sha256 !== model.model_sha256 ||
                !valid(q.artifact_sha256) ||
                q.artifact_sha256 !== model.artifact_sha256 ||
                !valid(q.test_sha256) ||
                q.test_sha256 !==
                    (match?.test.test_sha256 ??
                        first?.test_sha256 ??
                        model.evaluation?.dataset_sha256) ||
                (match
                    ? target !== "checkpoint" ||
                      !!q.first_evaluation ||
                      !validMatchQuote(
                          q,
                          match.test,
                          match.remaining,
                          match.inputLimit,
                      )
                    : !!q.matched_test) ||
                (!match &&
                    first &&
                    (target !== "checkpoint" ||
                        (q.action !== "blocked" &&
                            q.first_evaluation !== true) ||
                        q.metric !== first.metric ||
                        q.max_samples !== first.max_samples)) ||
                !Number.isSafeInteger(q.cleanup_seconds) ||
                q.cleanup_seconds < 0 ||
                !Number.isSafeInteger(q.max_samples) ||
                q.max_samples < 1 ||
                (previous &&
                    (previous.source_profile_sha256 !==
                        q.source_profile_sha256 ||
                        previous.max_samples !== q.max_samples ||
                        previous.metric !== q.metric)) ||
                typeof q.max_serving_usd !== "string" ||
                !/^[0-9]{1,12}(\.[0-9]{1,6})?$/.test(q.max_serving_usd) ||
                Number(q.max_serving_usd) <= 0 ||
                !validReview(q)
            )
                throw new Error("The estimate changed. Reopen this model.");
            const estimate = match?.estimate;
            if (
                estimate &&
                (pin !== estimate.profile ||
                    q.profile_sha256 !== estimate.profile ||
                    q.previous_attempt !== estimate.previous ||
                    (!previous && seconds !== estimate.limit.seconds) ||
                    (seconds === estimate.limit.seconds &&
                        q.remaining_hold_usd !==
                            estimate.limit.remaining_hold_usd))
            )
                throw new Error(
                    "The evaluation plan changed. Refresh results before starting.",
                );
            const plan = pair?.plan;
            if (
                plan &&
                (target !== "checkpoint" ||
                    q.first_evaluation ||
                    q.profile_sha256 !== plan.profile ||
                    pin !== plan.profile ||
                    (q.previous_grade ?? model.id) !== plan.evaluation ||
                    q.serving_seconds !== plan.seconds ||
                    q.metric !== plan.settings.metric ||
                    q.max_samples !== plan.settings.max_samples ||
                    managedMicros(q.max_serving_usd) !==
                        managedMicros(plan.hold_usd))
            )
                throw new Error(
                    "The evaluation plan changed. Refresh results before starting.",
                );
            if (handoff) {
                const tenant = studio.workspace?.tenant;
                if (
                    !first ||
                    !tenant ||
                    q.action === "blocked" ||
                    seconds !== handoff.seconds ||
                    !pin ||
                    pin !== q.profile_sha256 ||
                    (await sha256(
                        new Blob([
                            JSON.stringify([
                                tenant,
                                studio.workspaceId,
                                model.id,
                                q.quote_sha256,
                            ]),
                        ]),
                    )) !== handoff.fingerprint
                )
                    throw new Error(
                        "The evaluation changed. Get a new quote in MCP.",
                    );
                if (!current() || pin !== catalog?.compute?.profile_sha256)
                    return;
            }
            quote = q;
        } catch (e) {
            if (current()) {
                error =
                    e instanceof Error
                        ? e.message
                        : "Couldn’t verify the estimate.";
                if (
                    match &&
                    e instanceof ApiError &&
                    e.status === 409 &&
                    e.message.includes(
                        "Restore the run's exact compute profile",
                    )
                )
                    error =
                        "One checkpoint needs its original compute profile. Ask an operator to restore it or choose a different pair.";
            }
        } finally {
            busy = false;
        }
    }

    async function start(q: Quote) {
        if (
            !current() ||
            !canEvaluate ||
            busy ||
            quote !== q ||
            !available?.[q.target] ||
            studio.managed.pending ||
            studio.managed.refreshingProfile ||
            (model.first_evaluation && (!first || q.target !== "checkpoint"))
        )
            return;
        if (
            q.action === "blocked" ||
            expired ||
            sessionPrices(catalog, q) === false
        )
            return;
        if (
            !sameServingOwner(catalog, q) ||
            (match?.estimate &&
                catalog?.compute?.profile_sha256 !== match.estimate.profile)
        ) {
            quote = null;
            error = "The compute account changed. Review the estimate again.";
            return;
        }
        busy = true;
        error = "";
        try {
            const run = await submitManagedRun(
                studio,
                {
                    id: crypto.randomUUID(),
                    target: q.target,
                    ...(match ? { match_with: match.peer } : {}),
                    serving_seconds: q.serving_seconds,
                    max_serving_usd: q.max_serving_usd,
                    quote_sha256: q.quote_sha256,
                },
                path,
            );
            if (studio.epoch !== epoch || !studio.connected) return;
            studio.modelInventory.loaded = false;
            if (
                !run ||
                run.serving_from !== model.id ||
                run.evaluation_only !== q.target ||
                run.request?.serving_requests !== 0
            ) {
                studio.notify(
                    "Check the submission in Training before trying again.",
                    true,
                );
                return;
            }
            if (current()) {
                if (match) {
                    match.started(run.id);
                    return;
                }
                handoff?.close();
                openManagedRun(studio, run);
            }
        } catch (e) {
            if (current()) {
                if (e instanceof ApiError && e.status === 409)
                    expired =
                        e.message || "Review the new estimate before starting.";
                else
                    error =
                        e instanceof Error
                            ? e.message
                            : "Check the run in Training.";
            }
        } finally {
            busy = false;
            if (!expired) quote = null;
        }
    }
</script>

<section
    class="grid gap-2 rounded-md border p-3 text-sm"
    aria-label="Evaluation options"
>
    {#if pair}
        <strong class="[overflow-wrap:anywhere]">
            {pair.side} · {modelChoice(model, pair.qualifier)}
        </strong>
    {:else if first}
        <strong>
            {handoff ? modelChoice(model) : "Evaluate saved weights"}
        </strong>
        <p class="text-muted-foreground">
            Training finished. AWS had no GPU available for evaluation. Check
            the original test set without retraining. Inference stays off.
        </p>
    {:else if !scored}
        <div class="flex flex-wrap items-baseline justify-between gap-1">
            <strong>No base score yet</strong>
            {#if model.evaluation?.total}
                <span class="text-muted-foreground">
                    Original checkpoint · {model.evaluation.passed} / {model
                        .evaluation.total} correct
                </span>
            {/if}
        </div>
    {/if}
    {#if session}
        <p>Wait for the active run to finish before starting a check.</p>
        <Button
            size="sm"
            variant="outline"
            class="justify-self-start"
            onclick={() => openManagedRun(studio, { id: session })}
        >
            View active run
        </Button>
    {:else if !canEvaluate}
        <p>Ask a workspace operator or admin to run this evaluation.</p>
    {:else if studio.managed.pending && !busy}
        <p role="status">Check the previous submission in Training first.</p>
    {:else if !match && !first && (!canServeTrainedModel(model, catalog) || !model.evaluation?.dataset_sha256)}
        <p>
            A new check needs a stopped, passing checkpoint with a recorded test
            file and connected compute.
        </p>
    {:else if !first && !available?.base && !scored}
        <p>
            This workspace needs an approved worker to evaluate the original
            base.
        </p>
    {:else if quote}
        {@const q = quote}
        {@const sameAccount = sameServingOwner(catalog, q)}
        {#if !sameAccount}
            <p role="alert">Compute account changed. Reopen this model.</p>
        {:else if q.customer_compute}
            <p class="font-medium">{displayAccount(q.customer_compute)}</p>
        {:else if q.source_profile_sha256}
            <p>
                Uses the current AWS profile. This check has its own hold.
                {#if match}
                    The score stays with this pair.
                {:else}
                    You can reuse the score in other comparisons with the same
                    test settings.
                {/if}
            </p>
        {/if}
        {#if q.action !== "blocked" && sameAccount && !expired && sessionPrices(catalog, q) !== false}
            {@const title = match
                ? "This evaluation"
                : first
                  ? "Private evaluation"
                  : `Check the ${name(q.target)}`}
            <strong>{title} · ${q.max_serving_usd} maximum hold</strong>
            {#if match && q.remaining_checks === 2}
                <p>
                    Both checks · ${q.remaining_hold_usd} maximum at this duration.
                    Approve each separately.
                </p>
                {#if !q.pair_fits_budget}<p role="alert">
                        The current budget covers only one check. Review limits
                        before starting.
                    </p>{/if}
            {/if}
            <p class="text-muted-foreground">
                {#if match}Same {q.max_samples} held-out cases.
                {:else if first}
                    {@const count = Math.min(first.held_out, q.max_samples)}
                    {`${count} of ${first.held_out} test ${first.held_out === 1 ? "case" : "cases"}`}
                    · {first.metric.replaceAll("_", " ")} · {first.min_score.toLocaleString(
                        "en-US",
                        { style: "percent", maximumFractionDigits: 6 },
                    )} required.
                {:else if model.evaluation?.total && model.evaluation.total <= q.max_samples}
                    {model.evaluation.total} held-out {model.evaluation
                        .total === 1
                        ? "case"
                        : "cases"}.
                {:else}
                    Up to {q.max_samples} test cases.
                {/if}
                The GPU stops after grading or {sessionDuration(
                    q.serving_seconds,
                )}, whichever comes first.
                {#if q.serving_seconds < defaultSeconds}
                    Startup counts toward the shorter limit. Grading may time
                    out.
                {/if}
                {#if q.cleanup_seconds > 0}
                    The hold covers an extra {sessionDuration(
                        q.cleanup_seconds,
                    )} for cleanup.
                {/if}
            </p>
        {/if}
        {#if sameAccount && q.source_profile_sha256 && q.action !== "blocked" && !expired && sessionPrices(catalog, q) !== false && !handoff && !pair?.plan}
            {@const shorter = shorterWindow(q)}
            {#if shorter}
                <div class="flex flex-wrap items-center gap-2">
                    <p class="text-muted-foreground">
                        Previous startup and grading took about {sessionDuration(
                            q.evaluation_floor_seconds ?? 0,
                        )}. A shorter limit can time out.
                    </p>
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={busy}
                        onclick={() => review(q.target, q, shorter)}
                    >
                        Review {shorter / 60} min limit
                    </Button>
                </div>
            {:else if q.serving_seconds < defaultSeconds}
                <Button
                    variant="outline"
                    size="sm"
                    class="justify-self-start"
                    disabled={busy}
                    onclick={() => review(q.target, q, defaultSeconds)}
                >
                    Review default limit
                </Button>
            {/if}
        {/if}
        {#if sameAccount && (q.action !== "blocked" || expired || sessionPrices(catalog, q) === false)}
            <SessionPricing
                quote={q}
                {expired}
                recheck={() => review(q.target, q)}
            />
        {/if}
        {#if q.action === "blocked" && sameAccount && !expired && sessionPrices(catalog, q) !== false}
            {@const fit = pair?.plan
                ? undefined
                : shorterEvaluation(q, catalog)}
            <strong>
                Check the {name(q.target)} · {sessionDuration(
                    q.serving_seconds,
                )}
            </strong>
            <LaunchBlockers
                first={q.launch_blocked}
                checks={q.launch_blockers}
            />
            {#if fit?.serving_seconds}
                {@const window = fit.serving_seconds}
                <p>
                    {sessionDuration(window)} fits at {managedMoney(
                        fit.max_serving_usd,
                    )} maximum. Same test cases. Startup counts toward the limit,
                    so grading could time out.
                </p>
                <Button
                    class="justify-self-start"
                    size="sm"
                    disabled={busy}
                    onclick={() => review(q.target, q, window)}
                >
                    Review {sessionDuration(window)}
                </Button>
            {:else if fit}
                <p class="text-muted-foreground">
                    {sessionDuration(fit.minimum_seconds)} needs {managedMoney(
                        fit.minimum_hold_usd,
                    )}.
                    {#if fit.minimum_seconds > 60}
                        A shorter run could end before the previous startup and
                        grading time.
                    {:else}
                        The shortest suggested run is one minute.
                    {/if}
                </p>
            {/if}
        {/if}
        <div class="flex flex-wrap gap-2">
            {#if q.action === "blocked"}
                {#if sameAccount && !expired && sessionPrices(catalog, q) !== false}
                    <Button
                        size="sm"
                        variant="outline"
                        disabled={busy}
                        onclick={() => review(q.target, q)}
                    >
                        Recheck limits
                    </Button>
                {/if}
            {:else}
                <Button
                    size="sm"
                    disabled={busy ||
                        !!expired ||
                        !sameAccount ||
                        sessionPrices(catalog, q) === false}
                    onclick={() => start(q)}
                >
                    {busy ? "Starting…" : "Start evaluation"}
                </Button>
            {/if}
            <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onclick={() => {
                    quote = null;
                    pair?.close();
                    handoff?.close();
                }}
            >
                Cancel
            </Button>
        </div>
    {:else if pair || handoff}
        {#if busy}<p role="status">Checking cost…</p>{/if}
        {#if handoff && !busy}
            <Button
                class="justify-self-start"
                size="sm"
                variant="outline"
                onclick={handoff.close}
            >
                Dismiss
            </Button>
        {/if}
    {:else if first}
        <Button
            class="justify-self-start"
            size="sm"
            disabled={busy}
            onclick={() => review("checkpoint")}
        >
            {busy ? "Checking cost…" : "Review evaluation"}
        </Button>
    {:else if available?.base || available?.checkpoint}
        <p class="text-muted-foreground">
            Use the same held-out cases. Each check has its own cost limit and
            stops after grading.
        </p>
        <div class="flex flex-wrap gap-2">
            {#if available?.base}
                <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onclick={() => review("base")}
                >
                    Review base check
                </Button>
            {/if}
            {#if available?.checkpoint && scored}
                <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onclick={() => review("checkpoint")}
                >
                    Review checkpoint evaluation
                </Button>
            {/if}
        </div>
    {:else}
        <p>New evaluations are unavailable in this workspace.</p>
    {/if}
    {#if error}<p role="alert">{error}</p>{/if}
    {#if pair && (!quote || !canEvaluate)}
        <Button
            size="sm"
            variant="outline"
            class="justify-self-start"
            onclick={pair.close}
        >
            Back to comparison
        </Button>
    {/if}
</section>
