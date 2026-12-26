<script lang="ts">
    import { SvelteURLSearchParams } from "svelte/reactivity";
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { ApiError } from "#lib/api/errors.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        managedMoney,
        sessionDuration,
    } from "#lib/features/training/managed.ts";
    import { matchesPlan, type CheckpointPlan } from "./checkpoint-plan.ts";
    import { reusableTest } from "./matched-test.ts";
    import { canServeTrainedModel } from "./status.ts";
    import { modelName, modelChoice, distinguish } from "./identity.ts";
    import type { Comparison } from "./comparison.ts";
    import type { TrainedModel } from "./types.ts";
    import Recheck from "./recheck.svelte";

    let {
        choices,
        rows,
        unavailable,
        current,
    }: {
        choices: TrainedModel[];
        rows: Comparison[];
        unavailable: () => void;
        current: () => boolean;
    } = $props();
    const studio = useStudio();
    const catalog = $derived(studio.managed.catalog);
    const pin = $derived(catalog?.compute?.profile_sha256);
    const labels = $derived(distinguish(choices, modelName));
    const sides = $derived([rows[0].baseline, ...rows.map((r) => r.candidate)]);
    const models = $derived(
        sides.map((s) => choices.find((m) => m.id === s.run_id)!),
    );
    const allowed = $derived(
        ["admin", "operator"].includes(
            studio.workspace?.workspace_role ?? "",
        ) &&
            catalog?.evaluation_only?.checkpoint &&
            catalog.execution === "aws-sagemaker" &&
            !catalog.customer_compute &&
            !!pin &&
            /^[a-f0-9]{64}$/.test(pin) &&
            (rows[0].latest || sides.every((s) => !s.has_recheck)) &&
            new Set(sides.map((s) => s.model_sha256)).size === sides.length &&
            models.every((m) => m && canServeTrainedModel(m, catalog)) &&
            rows.every((row, i) => reusableTest(models[0], models[i + 1], row)),
    );
    let plan = $state.raw<CheckpointPlan | null>(null);
    let error = $state("");
    let busy = $state(false);
    let shorter = $state(false);
    let selected = $state<number | null>(null);
    const stop = new AbortController();
    onDestroy(() => stop.abort());
    const missing = $derived(
        plan?.checks.filter((c) => c.state === "needs_check").length ?? 0,
    );
    async function estimate() {
        const profile = pin;
        if (!allowed || !profile || busy || !current()) return;
        plan = null;
        selected = null;
        shorter = false;
        error = "";
        busy = true;
        const query = new SvelteURLSearchParams();
        for (const m of models.slice(1)) query.append("candidate", m.id);
        query.set("include_execution", "true");
        try {
            const data = await studio.api<CheckpointPlan>(
                "/v1/managed-runs/" + models[0].id + "/recheck-plan?" + query,
                {
                    signal: stop.signal,
                    headers: { "X-Faraday-Profile-SHA256": profile },
                },
            );
            if (stop.signal.aborted || !current() || !allowed) return;
            if (
                pin !== profile ||
                !matchesPlan(
                    data,
                    sides,
                    models[0].source.id!,
                    profile,
                    Math.min(
                        900,
                        catalog?.time_limits?.serving_seconds || 86400,
                    ),
                )
            ) {
                error =
                    "The results or prices changed. Refresh results and check again.";
                return;
            }
            plan = data;
        } catch (e) {
            if (stop.signal.aborted || !current()) return;
            if (
                e instanceof ApiError &&
                [401, 403, 404].includes(e.status ?? 0)
            ) {
                unavailable();
                return;
            }
            error =
                "Couldn’t verify the evaluation limits. Refresh results and check the active runs.";
        } finally {
            busy = false;
        }
    }
</script>

{#if allowed}
    {#if plan && plan.profile_sha256 === pin}
        {@const total = shorter ? plan.shorter! : plan.standard}
        <section
            aria-label="Evaluation plan"
            class="grid min-w-0 gap-3 rounded-lg border p-3 text-sm"
        >
            <div class="flex flex-wrap items-baseline justify-between gap-1">
                <strong>
                    {`${missing} ${missing === 1 ? "check" : "checks"} left · ${plan.held_out_cases} cases each`}
                </strong>
                <span class="font-medium tabular-nums">
                    {managedMoney(total.hold_usd)} maximum hold
                </span>
            </div>
            {#if missing}
                {#if plan.shorter}
                    <fieldset
                        class="grid min-w-0 gap-1"
                        disabled={selected !== null}
                    >
                        <legend class="sr-only">Evaluation time limits</legend>
                        <label class="flex flex-wrap items-center gap-2">
                            <input
                                type="radio"
                                bind:group={shorter}
                                value={false}
                            />
                            Default limits · {managedMoney(
                                plan.standard.hold_usd,
                            )}
                        </label>
                        <label class="flex flex-wrap items-center gap-2">
                            <input
                                type="radio"
                                bind:group={shorter}
                                value={true}
                            />
                            Shorter limits · {managedMoney(
                                plan.shorter.hold_usd,
                            )}
                        </label>
                        {#if shorter}
                            <p class="text-muted-foreground">
                                Shorter limits allow two extra minutes after the
                                last recorded startup and grading time. A slower
                                run could time out.
                            </p>
                        {/if}
                    </fieldset>
                {/if}
                <p role="status">
                    {#if Number(total.shortfall_usd) > 0}
                        {managedMoney(total.shortfall_usd)} over budget.
                    {:else}
                        Fits the current budget.
                    {/if}
                    Includes cleanup. Nothing reserved. Review each start separately.
                </p>
            {:else}
                <p>All scores use the same grader and inference settings.</p>
            {/if}
            <ul class="grid min-w-0 divide-y">
                {#each plan.checks as check, i (check.run_id)}
                    {@const model = models[i]}
                    {@const qualifier = labels.get(model.id)}
                    {@const name = modelChoice(model, qualifier)}
                    {@const limit =
                        (shorter && check.shorter) || check.standard}
                    <li
                        class="flex min-w-0 flex-wrap items-center justify-between gap-2 py-2"
                    >
                        <div class="min-w-0 break-words">
                            {name}
                            {#if limit && sides[i].receipt_verified}
                                <p class="text-muted-foreground">
                                    {sides[i].grader_sha256 !==
                                    plan.grader_sha256
                                        ? "Grader changed"
                                        : "Inference settings changed"}
                                </p>
                            {/if}
                        </div>
                        {#if limit}
                            <div class="flex flex-wrap items-center gap-2">
                                <span
                                    class="text-muted-foreground tabular-nums"
                                >
                                    {sessionDuration(limit.seconds)} · {managedMoney(
                                        limit.hold_usd,
                                    )}
                                </span>
                                {#if selected === null}
                                    <Button
                                        size="sm"
                                        variant="outline"
                                        aria-label={"Review check for " + name}
                                        disabled={!!studio.managed.pending ||
                                            studio.managed.refreshingProfile}
                                        onclick={() => (selected = i)}
                                    >
                                        Review
                                    </Button>
                                {/if}
                            </div>
                            {#if selected === i}
                                <div class="w-full min-w-0">
                                    <Recheck
                                        {model}
                                        scored
                                        pair={{
                                            qualifier,
                                            side:
                                                i === 0
                                                    ? "Baseline"
                                                    : "Candidate",
                                            plan: {
                                                ...limit,
                                                profile: plan.profile_sha256,
                                                evaluation:
                                                    check.evaluation_run_id,
                                                settings: plan.settings,
                                            },
                                            close: () => (selected = null),
                                        }}
                                    />
                                </div>
                            {/if}
                        {:else}
                            <span class="text-muted-foreground">
                                Already graded
                            </span>
                        {/if}
                    </li>
                {/each}
            </ul>
            {#if selected === null}
                <Button
                    size="sm"
                    class="justify-self-start"
                    variant="ghost"
                    onclick={estimate}
                >
                    Refresh estimate
                </Button>
            {/if}
        </section>
    {:else}
        <Button
            class="justify-self-start"
            size="sm"
            variant="outline"
            disabled={busy}
            onclick={estimate}
        >
            {busy ? "Checking limits…" : "Estimate remaining checks"}
        </Button>
        {#if error}<p role="alert" class="text-sm">{error}</p>{/if}
    {/if}
{/if}
