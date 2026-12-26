<script lang="ts">
    import { onMount, onDestroy } from "svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import {
        managedMoney,
        sessionDuration,
    } from "#lib/features/training/managed.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { ApiError } from "#lib/api/errors.ts";
    import { modelChoice } from "./identity.ts";
    import type { TrainedModel } from "./types.ts";
    import type { Comparison } from "./comparison.ts";
    import {
        checkMatch,
        validMatchPlan,
        type MatchPlan,
        reusedScore,
        type MatchReview,
    } from "./matched-test.ts";
    import Recheck from "./recheck.svelte";
    let {
        a,
        b,
        original,
        qualifiers,
        close,
        complete,
        current,
    }: {
        a: TrainedModel;
        b: TrainedModel;
        original: Comparison;
        qualifiers: Map<string, string>;
        close: () => void;
        complete: (result: Comparison) => void;
        current: () => boolean;
    } = $props();
    const studio = useStudio();
    let data = $state<MatchReview>();
    let plan = $state.raw<MatchPlan>();
    let shorter = $state(false);
    const catalog = $derived(studio.managed.catalog);
    const pin = $derived(catalog?.compute?.profile_sha256);
    const operator = $derived(
        ["admin", "operator"].includes(studio.workspace?.workspace_role ?? ""),
    );
    const price = $derived(shorter ? plan?.shorter : plan?.standard);
    const outdated = $derived(!!plan && pin !== plan.profile_sha256);
    let error = $state("");
    let checking = $state("");
    let loading = $state(false);
    let submitted = $state("");
    let timer: ReturnType<typeof setTimeout> | undefined;
    let alive = true;
    onDestroy(() => {
        alive = false;
        clearTimeout(timer);
    });
    onMount(() => {
        void refresh();
    });
    const items = $derived(data ? [data.baseline, data.candidate] : []);
    const active = $derived(items.some((i) => i.state === "active"));
    const remaining = $derived(
        items.filter((i) => i.state === "ready" || i.state === "retry").length,
    );
    const status = {
        ready: "Needs evaluation",
        retry: "No grade",
        active: "In progress",
        graded: "Score saved",
    };
    const refreshLabel = {
        execution_changed: "Inference settings changed · Recheck required",
        grader_changed: "Grader changed · Recheck required",
    };

    // A plan includes the same review as the read-only comparison, plus
    // the total across missing sides. Do not create either start quote here.
    async function readPair(): Promise<{
        review: MatchReview;
        estimate?: MatchPlan;
    }> {
        const profile = pin;
        const read = () =>
            studio.api<MatchReview>(
                `/v1/trained-models/${a.id}/compare/${b.id}/matched?include_execution=true`,
            );
        if (
            !profile ||
            !operator ||
            !catalog?.evaluation_only?.checkpoint ||
            catalog.execution !== "aws-sagemaker" ||
            catalog.customer_compute ||
            studio.managed.pending ||
            [a, b].some((m) => m.source.evidence_kind !== "synthetic")
        ) {
            return { review: await read() };
        }
        let progress: MatchReview | undefined;
        if (
            submitted ||
            active ||
            [a, b].some((m) => m.serving_session || m.serving.session_id)
        ) {
            progress = await read();
            // Poll without pricing until cleanup. Then price just the missing side.
            if (
                !alive ||
                !current() ||
                progress.comparison ||
                [progress.baseline, progress.candidate].some(
                    (item) => item.state === "active",
                )
            )
                return { review: progress };
        }
        try {
            const estimate = await studio.api<MatchPlan>(
                `/v1/managed-runs/${a.id}/recheck-plan?candidate=${b.id}&include_execution=true&matched=true`,
                { headers: { "X-Faraday-Profile-SHA256": profile } },
            );
            if (
                profile !== pin ||
                !validMatchPlan(
                    estimate,
                    profile,
                    Math.min(
                        900,
                        catalog?.time_limits?.serving_seconds || 86400,
                    ),
                )
            )
                throw new Error();
            return { review: estimate, estimate };
        } catch (e) {
            // A busy or unpriceable pair can still have a saved result or
            // an active check to follow. Never treat an old price as current.
            if (
                e instanceof ApiError &&
                e.status === 409 &&
                profile === pin &&
                alive &&
                current()
            )
                return { review: progress ?? (await read()) };
            throw e;
        }
    }

    async function refresh() {
        if (!current() || !alive || loading || checking) return;
        clearTimeout(timer);
        loading = true;
        error = "";
        try {
            const { review, estimate } = await readPair();
            if (!alive || !current()) return;
            const next = checkMatch(review, a, b, original, studio.workspaceId);
            if (
                submitted &&
                ![next.baseline, next.candidate].some(
                    (i) => i.evaluation_run_id === submitted,
                )
            )
                throw new Error();
            submitted = "";
            shorter = false;
            plan = estimate;
            data = next;
            if (next.comparison) complete(next.comparison);
            else if (active) timer = setTimeout(() => void refresh(), 5000);
        } catch (e) {
            if (!alive || !current()) return;
            data = undefined;
            plan = undefined;
            error =
                e instanceof ApiError && e.status === 409
                    ? e.message
                    : "Couldn’t verify this pair. Check both runs before starting.";
        } finally {
            loading = false;
        }
    }

    function started(id: string) {
        checking = "";
        data = undefined;
        submitted = id;
        void refresh();
    }
</script>

<section
    aria-label="Matched evaluation"
    class="grid gap-3 rounded-md border p-3 text-sm"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <strong>Matched evaluation</strong>
        <Button size="sm" variant="outline" onclick={close}>
            Back to saved results
        </Button>
    </div>
    {#if error}<p role="alert">{error}</p>
        {#if submitted}<Button
                variant="outline"
                onclick={() => openManagedRun(studio, { id: submitted })}
            >
                View submitted run
            </Button>{/if}
    {:else if data}
        {@const s = data.matched_test.settings}
        <div>
            <p class="font-medium">
                {s.max_samples} test cases · {s.metric.replaceAll("_", " ")} · {s.min_score.toLocaleString(
                    "en-US",
                    { style: "percent", maximumFractionDigits: 6 },
                )} required
            </p>
            <p class="text-muted-foreground">
                {#if data.max_input_tokens}
                    {data.max_input_tokens.toLocaleString("en-US")} input tokens ·
                {/if}
                {s.max_tokens} output tokens · {s.request_timeout_seconds}s per
                case. No customer traffic.
            </p>
        </div>
        {#if remaining === 1 && !active}
            <p class="font-medium" role="status">
                1 score reused · 1 evaluation left
            </p>
        {:else if remaining === 2}
            <p class="font-medium" role="status">2 evaluations left</p>
        {/if}
        {#if outdated}
            <p role="alert">
                Compute settings changed. Refresh results for the current price.
            </p>
        {:else if price && plan && !checking && !loading}
            <div
                class="grid gap-1.5 rounded-md bg-muted/40 p-3 tabular-nums"
                aria-label="Evaluation budget"
                role="group"
            >
                <div
                    class="flex flex-wrap items-baseline justify-between gap-1"
                >
                    <strong>
                        {managedMoney(price.remaining_hold_usd)} maximum hold
                    </strong>
                    <span class="text-muted-foreground">
                        {#if remaining === 2}{managedMoney(price.hold_usd)} each ·
                        {/if}{sessionDuration(price.seconds)} per check
                    </span>
                </div>
                <p>
                    {#if Number(price.shortfall_usd) > 0}{managedMoney(
                            price.shortfall_usd,
                        )} over budget.{:else}Fits the current budget.{/if} Includes
                    cleanup. Nothing reserved.
                </p>
                {#if plan.shorter && plan.standard}
                    <label class="flex items-center gap-2">
                        <input type="checkbox" bind:checked={shorter} />
                        Use {sessionDuration(plan.shorter.seconds)} per check · {managedMoney(
                            plan.shorter.remaining_hold_usd,
                        )} total
                    </label>
                    {#if shorter}
                        <p class="text-muted-foreground">
                            This adds two minutes to the longest recorded time.
                            A slower GPU start can still time out.
                        </p>
                    {/if}
                {/if}
            </div>
        {/if}
        {#each items as item, i (item.run_id)}
            {@const score = reusedScore(
                item,
                data.matched_test,
                i ? original.candidate : original.baseline,
            )}
            {@const model = i ? b : a}
            {@const label = i ? "Candidate" : "Baseline"}
            {@const qualifier = qualifiers.get(item.run_id)}
            {#if checking === item.run_id}
                <Recheck
                    {model}
                    scored={true}
                    pair={{
                        qualifier,
                        side: label,
                        match: {
                            peer: i ? a.id : b.id,
                            test: data.matched_test,
                            inputLimit: data.max_input_tokens,
                            remaining,
                            estimate:
                                plan && price
                                    ? {
                                          profile: plan.profile_sha256,
                                          previous: item.evaluation_run_id,
                                          limit: price,
                                      }
                                    : undefined,
                            started,
                        },
                        close: () => {
                            checking = "";
                        },
                    }}
                />
            {:else}
                <div
                    class="flex flex-wrap items-center justify-between gap-2 border-t pt-3"
                >
                    <div class="min-w-0 [overflow-wrap:anywhere]">
                        <div>{label} · {modelChoice(model, qualifier)}</div>
                        <div class="text-muted-foreground">
                            {item.refresh_reason
                                ? refreshLabel[item.refresh_reason]
                                : score
                                  ? `Score saved · ${score.passed} of ${score.total} passed`
                                  : status[item.state]}
                        </div>
                    </div>
                    {#if item.state === "active" || item.state === "graded" || item.refresh_reason}
                        <Button
                            size="sm"
                            variant="outline"
                            onclick={() =>
                                openManagedRun(studio, {
                                    id: item.evaluation_run_id!,
                                })}
                        >
                            {item.refresh_reason
                                ? "View previous run"
                                : "View run"}
                        </Button>
                    {/if}
                    {#if (item.state === "ready" || item.state === "retry") && !checking && !active && !outdated && catalog?.evaluation_only?.checkpoint && operator}
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={loading || !!studio.managed.pending}
                            onclick={() => {
                                checking = item.run_id;
                            }}
                        >
                            Review {label.toLowerCase()} cost
                        </Button>
                    {/if}
                </div>
            {/if}
        {/each}
        {#if !active && !checking}
            {#if !studio.managed.catalog?.evaluation_only?.checkpoint}
                <p>Connect a worker that can evaluate saved checkpoints.</p>
            {:else if !operator}
                <p>Ask a workspace operator or admin to run this evaluation.</p>
            {:else if studio.managed.pending}
                <p>Check the previous submission in Training first.</p>
            {/if}
        {/if}
        <p class="text-xs text-muted-foreground">
            This comparison leaves both models’ release checks unchanged.
        </p>
    {:else}<p role="status">Checking saved runs…</p>{/if}
    {#if !checking && (data || error)}
        <Button
            size="sm"
            variant="outline"
            class="justify-self-start"
            disabled={loading}
            onclick={() => void refresh()}
        >
            Refresh results
        </Button>
    {/if}
</section>
