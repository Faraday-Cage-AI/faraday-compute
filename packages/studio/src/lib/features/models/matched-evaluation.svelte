<script lang="ts">
    import { onMount, onDestroy } from "svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { ApiError } from "#lib/api/errors.ts";
    import { modelChoice } from "./identity.ts";
    import type { TrainedModel } from "./types.ts";
    import type { Comparison } from "./comparison.ts";
    import {
        checkMatch,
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

    async function refresh() {
        if (!current() || !alive || loading || checking) return;
        clearTimeout(timer);
        loading = true;
        error = "";
        try {
            const r = await studio.api<MatchReview>(
                `/v1/trained-models/${a.id}/compare/${b.id}/matched?include_execution=true`,
            );
            if (!alive || !current()) return;
            const next = checkMatch(r, a, b, original, studio.workspaceId);
            if (
                submitted &&
                ![next.baseline, next.candidate].some(
                    (i) => i.evaluation_run_id === submitted,
                )
            )
                throw new Error();
            submitted = "";
            data = next;
            if (next.comparison) complete(next.comparison);
            else if (active) timer = setTimeout(() => void refresh(), 5000);
        } catch (e) {
            if (!alive || !current()) return;
            data = undefined;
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
                    {#if (item.state === "ready" || item.state === "retry") && !checking && !active && studio.managed.catalog?.evaluation_only?.checkpoint && ["admin", "operator"].includes(studio.workspace?.workspace_role ?? "")}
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
            {:else if !["admin", "operator"].includes(studio.workspace?.workspace_role ?? "")}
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
