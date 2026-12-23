<script lang="ts">
    import TrainingEstimate from "./training-pricing.svelte";
    import type { TrainingPricing } from "./training-pricing.ts";
    import {
        type CustomerCompute,
        displayAccount,
    } from "./customer-compute.ts";
    import { distinguish } from "#lib/features/models/identity.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import {
        canServeManagedRun,
        managedMoney,
        managedRunTitle,
    } from "./managed.ts";
    import { openManagedRun } from "./open.ts";
    import { openSavedServing } from "./serving.ts";
    import type {
        ManagedWorkflow,
        ManagedComputeRate,
        ManagedRun,
        SavedModelMatch,
    } from "./types.ts";

    let {
        plan,
        customer,
        rates,
        pricing,
        instance,
        runId,
        match,
        onleave,
        action,
        onreview,
    }: {
        onreview?: (run: ManagedRun) => void;
        plan: ManagedWorkflow;
        customer?: CustomerCompute;
        pricing?: TrainingPricing;
        rates?: ManagedComputeRate["gpu_rates"];
        instance?: string;
        runId?: string;
        match?: SavedModelMatch;
        onleave?: () => void;
        action?: string;
    } = $props();
    const studio = useStudio();
    const limits = $derived(plan.limits_usd);
    const instances = $derived(
        rates ? (instance ? [instance] : Object.keys(rates.training)) : [],
    );
    const options = $derived(
        (studio.managed.items ?? []).filter(
            (run) => run.workflow && run.id !== runId,
        ),
    );
    const qualifiers = $derived(distinguish(options, managedRunTitle));
    let selected = $state("");
    const priorRun = $derived(options.find((run) => run.id === selected));
    const previous = $derived(priorRun?.workflow);
    const labels = {
        data: "Data",
        training: "Training",
        evaluation: "Evaluation",
        deployment: "Serving",
        budget: "Budget",
    };
    const changes = $derived.by(() => {
        if (!previous) return [];
        const changed = (Object.keys(labels) as (keyof typeof labels)[])
            .filter((key) => plan.stages[key] !== previous.stages[key])
            .map((key) => labels[key]);
        if (plan.profile_sha256 !== previous.profile_sha256)
            changed.push("Compute profile");
        return changed;
    });
    function reviewSaved() {
        if (!match || studio.managed.pending || !studio.connected) return;
        const selected = match;
        if (selected.action === "start") {
            // Obtain a fresh read-only quote, with the reviewed limits, even when
            // the operator reported a price in the training preview.
            if (openSavedServing(studio, { id: selected.run_id }, selected))
                onleave?.();
        } else {
            onleave?.();
            openManagedRun(studio, {
                id:
                    selected.action === "saved"
                        ? selected.run_id
                        : selected.session_id,
            });
        }
    }
    const instructions: Record<string, string> = {
        review_policy: "Set a minimum score before approving training.",
        approve_training: "Approval covers training and the checks shown here.",
        approve_training_and_serving:
            "Approval also starts inference if the model passes.",
        review_failed_check:
            "Review the failed check before trying another run. This model was not published.",
        inspect_operation:
            "Check the provider operation and outstanding holds before retrying.",
        open_capacity_retry:
            "Open the retry session to check the evaluation and charges.",
        inspect_failure:
            "Check the failure and outstanding holds before retrying.",
        wait_for_cleanup: "Wait for shutdown before starting another session.",
        review_serving_quote:
            "Review a new quote in Models to start another session.",
        review_reward_model:
            "Review this reward model before starting policy training.",
        review_stopped_run: "Review the stopped run before starting again.",
    };
</script>

{#if customer}
    <section
        aria-label="Compute account"
        class="rounded-lg border bg-muted/30 p-3 text-sm"
    >
        <p class="font-medium">{displayAccount(customer)}</p>
        <p class="text-xs text-muted-foreground">
            Your account pays for compute. Estimates exclude credits.
        </p>
    </section>
{/if}
{#if pricing}
    <TrainingEstimate
        {pricing}
        requests={plan.serving_requests}
        reviewed={rates?.reviewed_on}
    />
{:else if rates && instances.length}
    <details class="min-w-0 rounded-lg border bg-card text-sm">
        <summary class="cursor-pointer px-3 py-2 font-medium">
            GPU prices{rates.reviewed_on ? " · " + rates.reviewed_on : ""}
        </summary>
        <div class="space-y-2 border-t p-3">
            {#each instances as gpu (gpu)}
                <p class="break-words">
                    <span class="font-medium">{gpu}</span>
                    · Training {managedMoney(
                        rates.training[gpu],
                    )}/h{#if plan.engine !== "reward"}
                        · {plan.serving_requests
                            ? "Evaluation and serving"
                            : "Evaluation"}
                        {managedMoney(rates.serving[gpu])}/h{/if}
                </p>
            {/each}
            <p class="text-xs text-muted-foreground">
                {#if instance}Only this GPU type is eligible.
                {:else if instances.length > 1}Each stage tries the lowest
                    hourly price first, subject to capacity.{/if}
                The budget hold uses the approved ceiling before credits.
            </p>
        </div>
    </details>
{/if}
{#if match && !runId}
    <section
        aria-label="Matching model"
        class="flex min-w-0 flex-col items-start gap-2 rounded-lg border bg-muted/40 p-3 text-sm"
    >
        <p class="font-medium">
            {match.action === "reuse"
                ? "Model already running"
                : match.action === "wait"
                  ? "Session already requested"
                  : "Matching model saved"}
            <span class="font-mono text-xs font-normal text-muted-foreground">
                · {match.run_id.slice(0, 8)}
            </span>
        </p>
        <p class="text-muted-foreground">
            Same data, recipe and evaluation.
            {#if match.action === "start"}
                Skip the {managedMoney(limits.training)} training hold. A new session
                checks the weights again and reserves {managedMoney(
                    match.compute_hold_usd,
                )} for compute.
            {:else if match.action === "saved"}
                Open the results without training again.
            {:else}
                This session keeps its existing limits. No new compute hold.
            {/if}
        </p>
        <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={Boolean(studio.managed.pending)}
            onclick={reviewSaved}
        >
            {match.action === "start"
                ? "Review inference"
                : match.action === "saved"
                  ? "View saved run"
                  : "View session"}
        </Button>
        <p class="text-xs text-muted-foreground">
            Starting a new run trains the model again.
        </p>
    </section>
{/if}
<details class="min-w-0 rounded-lg border bg-card text-sm">
    <summary class="cursor-pointer px-3 py-2 font-medium">
        Run plan · {managedMoney(limits.combined)} limit
    </summary>
    <div class="flex min-w-0 flex-col gap-3 border-t p-3">
        {#if action && instructions[action]}
            <p>{instructions[action]}</p>
        {/if}
        <dl class="grid grid-cols-[1fr_auto] gap-2 tabular-nums">
            <dt>Training</dt>
            <dd class="text-right">{managedMoney(limits.training)}</dd>
            {#if plan.engine === "reward" && Number(limits.evaluation_and_serving) > 0}
                <dt>Serving allowance</dt>
                <dd class="text-right">
                    {managedMoney(limits.evaluation_and_serving)}
                </dd>
            {:else if plan.engine !== "reward"}
                <dt>
                    {plan.serving_requests
                        ? "Evaluation and serving"
                        : "Evaluation"}
                </dt>
                <dd class="text-right">
                    {managedMoney(limits.evaluation_and_serving)}
                </dd>
                {#if plan.serving_requests}
                    <dt>Up to {plan.serving_requests} inference requests</dt>
                    <dd class="text-right">{managedMoney(limits.requests)}</dd>
                {/if}
            {/if}
            {#if limits.capacity_retry}
                <dt>One GPU retry if needed</dt>
                <dd class="text-right">
                    {managedMoney(limits.capacity_retry)}
                </dd>
            {/if}
            {#if limits.archive}
                <dt>Monthly archive reserve</dt>
                <dd class="text-right">{managedMoney(limits.archive)}</dd>
            {/if}
        </dl>
        <p class="text-xs text-muted-foreground">
            {#if limits.archive}The archive reserve adjusts to the published
                size.
            {/if}
            Charges are recorded separately.
        </p>
        {#if plan.metric}
            <p>
                {plan.engine === "harbor" ? "Harbor" : "Held-out test"} · {plan.metric.replaceAll(
                    "_",
                    " ",
                )}
                {#if plan.minimum !== null}
                    · at least {Number((plan.minimum * 100).toFixed(6))}%{/if}
                {#if plan.raw_order_check}
                    · zero unsafe shipments{/if}
            </p>
        {/if}
        {#if options.length}
            <label class="flex min-w-0 flex-col gap-1 font-medium">
                Compare settings
                <select
                    class="w-full min-w-0 rounded-md border bg-background px-2 py-1.5 font-normal"
                    bind:value={selected}
                >
                    <option value="">Choose another run</option>
                    {#each options as run (run.id)}
                        <option value={run.id}>
                            {[
                                managedRunTitle(run),
                                qualifiers.get(run.id),
                                run.request?.model,
                            ]
                                .filter(Boolean)
                                .join(" · ")}
                        </option>
                    {/each}
                </select>
            </label>
            {#if previous}
                <div role="status">
                    <p>
                        {changes.length
                            ? "Changed · " + changes.join(", ")
                            : "Same settings"}
                    </p>
                    {#if !runId && match?.run_id !== priorRun?.id && previous.stages.training === plan.stages.training && plan.engine !== "reward"}
                        <p class="mt-1 text-xs text-muted-foreground">
                            Starting this run trains again.
                            {#if previous.stages.evaluation !== plan.stages.evaluation}
                                Evaluation settings changed. A past score cannot
                                confirm this check.
                            {/if}
                        </p>
                        {#if onreview && priorRun && previous.stages.evaluation === plan.stages.evaluation && !studio.managed.catalog?.inference_budget_unavailable && canServeManagedRun(priorRun, studio.managed.catalog)}
                            {@const candidate = priorRun}
                            <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                class="mt-2"
                                onclick={() => onreview?.(candidate)}
                            >
                                Review saved model
                            </Button>
                        {/if}
                    {/if}
                </div>
            {/if}
        {/if}
        <details class="text-xs text-muted-foreground">
            <summary class="cursor-pointer">
                Version · {plan.version_sha256.slice(0, 12)}
            </summary>
            <dl class="mt-2 grid gap-2">
                {#each [["Plan", plan.version_sha256], ["Training file", plan.training_file_sha256], ["Base model", plan.model_sha256], ["Test file", plan.test_file_sha256], ["Evaluation code", plan.harness_sha256], ["Compute profile", plan.profile_sha256]] as [label, digest] (label)}
                    {#if digest}
                        <div>
                            <dt>{label}</dt>
                            <dd class="font-mono break-all text-foreground">
                                {digest}
                            </dd>
                        </div>
                    {/if}
                {/each}
            </dl>
        </details>
    </div>
</details>
