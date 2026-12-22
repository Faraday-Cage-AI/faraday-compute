<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import LaunchBlockers from "#lib/features/training/launch-blockers.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import {
        managedMoney,
        submitManagedRun,
        trainingProfile,
    } from "#lib/features/training/managed.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import RequestFitAction from "#lib/features/training/request-fit.svelte";
    import {
        guidedFit,
        matchesReduction,
        type GuidedReview,
    } from "#lib/features/training/request-fit.ts";
    import AfterEvaluation from "#lib/features/training/after-evaluation.svelte";
    import { quotePricesMatch } from "#lib/features/training/gpu.ts";
    import RunPlan from "#lib/features/training/run-plan.svelte";
    import type {
        ManagedComputeRate,
        ManagedSubmission,
        SavedModelMatch,
    } from "#lib/features/training/types.ts";
    import type { WorkflowEnvironment } from "./types.ts";
    import { workflowChoice } from "./workflow-choice.ts";

    interface Quote extends GuidedReview {
        gpu_rates?: ManagedComputeRate["gpu_rates"];
        saved_model?: SavedModelMatch;
        next_action?: string;
        profile_sha256?: string;
        request: ManagedSubmission & {
            source: { id: string };
            model: string;
            recipe: { method: string; max_steps: number; lora_rank: number };
            serving_requests: number;
            serving_seconds: number;
            evaluation: { min_score: number };
        };
        compute_hold_usd: string;
        inference_hold_usd: string;
        idle_seconds?: number;
        reserved: boolean;
    }
    let {
        environment,
        blocked,
    }: { environment: WorkflowEnvironment; blocked: boolean } = $props();
    const studio = useStudio();
    const catalog = $derived(studio.managed?.catalog);
    const options = $derived(
        catalog?.training_options?.filter(
            ({ method }) => method === "grpo_env" || method === "sft_env",
        ) ?? [],
    );
    const choices = $derived(
        options
            .flatMap(({ method, models }) =>
                models.map((model) => ({ method, model })),
            )
            .sort(
                (a, b) =>
                    Number(a.method === "grpo_env") -
                    Number(b.method === "grpo_env"),
            ),
    );
    let selected = $state<string>("");
    let requests = $state<number | undefined>();
    let quote = $state<Quote | null>(null);
    const fit = $derived(guidedFit(quote, catalog?.save_after_evaluation));
    let epoch = $state(-1);
    let busy = $state(false);
    let issue = $state("");
    const comparison = $derived(
        blocked || studio.managed?.error
            ? undefined
            : workflowChoice(environment, studio.managed?.items ?? []),
    );
    const selection = $derived(
        selected ||
            (comparison?.pick
                ? comparison.pick.method +
                  ":" +
                  comparison.pick.run.request?.model
                : ""),
    );
    const choice = $derived(
        choices.find((c) => c.method + ":" + c.model === selection) ??
            choices[0],
    );
    const disabled = $derived(
        blocked || busy || !!studio.managed?.pending || !studio.connected,
    );
    function reduceRequests() {
        if (
            disabled ||
            !fit ||
            !quote ||
            epoch !== studio.epoch ||
            quote.request.source.id !== environment.id ||
            quote.request.recipe.method !== choice?.method ||
            quote.request.model !== choice?.model
        )
            return;
        selected = choice.method + ":" + choice.model;
        requests = fit.serving_requests;
        return review(quote);
    }
    async function review(reducedFrom?: Quote) {
        if (disabled || !choice) return;
        quote = null;
        busy = true;
        issue = "";
        epoch = studio.epoch;
        const id = crypto.randomUUID();
        try {
            const proposal = await studio.post<Quote>(
                "/v1/managed-runs/prepare?include_blocked=true",
                {
                    id,
                    name:
                        choice.method === "grpo_env"
                            ? "harbor-rl"
                            : "harbor-sft",
                    dataset: environment.id,
                    method: choice.method,
                    model: choice.model,
                    metric: environment.metric ?? "exact_match",
                    max_steps: 32,
                    lora_rank: 16,
                    ...(requests !== undefined
                        ? { serving_requests: requests }
                        : {}),
                    batch_size: 4,
                    gradient_accumulation_steps: 1,
                },
            );
            if (
                proposal?.reserved !== false ||
                proposal.request.id !== id ||
                (reducedFrom && !matchesReduction(reducedFrom, proposal)) ||
                proposal.request.source.id !== environment.id ||
                proposal.request.model !== choice.model ||
                (requests !== undefined &&
                    proposal.request.serving_requests !== requests) ||
                proposal.request.recipe.method !== choice.method
            )
                throw new Error("The run changed. Review it again.");
            if (epoch !== studio.epoch) return;
            trainingProfile(catalog, proposal);
            if (!quotePricesMatch(catalog, proposal))
                throw new Error("GPU prices changed. Review training again.");
            quote = proposal;
        } catch (error) {
            issue =
                error instanceof Error
                    ? error.message
                    : "Could not check the training allowance.";
        } finally {
            busy = false;
        }
    }
    async function start() {
        if (
            disabled ||
            !quote ||
            quote.launch_blocked ||
            epoch !== studio.epoch
        )
            return;
        busy = true;
        issue = "";
        try {
            if (!quotePricesMatch(catalog, quote))
                throw new Error("GPU prices changed. Review training again.");
            const run = await submitManagedRun(
                studio,
                quote.request,
                undefined,
                quote.profile_sha256,
                quote.workflow?.version_sha256,
            );
            quote = null;
            if (run && epoch === studio.epoch) openManagedRun(studio, run);
            else issue = "Check Training for this run before trying again.";
        } catch (error) {
            quote = null;
            issue =
                error instanceof Error
                    ? error.message
                    : "Check Training for the run status.";
        } finally {
            busy = false;
        }
    }
</script>

{#if catalog?.available && choices.length && environment.policy.project === catalog.project && (!(catalog.synthetic_only || catalog.customer_sft_only || catalog.customer_preferences) || environment.evidence_kind === "synthetic")}
    {#if comparison && !quote}
        <section
            aria-label="Compare saved runs"
            class="flex flex-col gap-3 rounded-xl border bg-card p-4 text-sm"
        >
            <div>
                <h3 class="font-medium">
                    {comparison.pick
                        ? "Use " + comparison.pick.name
                        : "Saved results"}
                </h3>
                <p class="text-muted-foreground">{comparison.reason}</p>
            </div>
            <div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {#each comparison.rows as row (row.run.id)}
                    <button
                        type="button"
                        class="rounded-lg border p-3 text-left hover:bg-muted focus-visible:ring-2"
                        onclick={() => openManagedRun(studio, row.run)}
                    >
                        <span
                            class="flex items-center justify-between gap-2 font-medium"
                        >
                            {row.name}
                            <span class="tabular-nums">
                                {row.passed}/{row.total}
                            </span>
                        </span>
                        <span
                            class="block text-xs text-muted-foreground tabular-nums"
                        >
                            {row.cost === null
                                ? "Cost unavailable"
                                : managedMoney(row.cost) +
                                  " / pass"}{row.p95 === null
                                ? ""
                                : " · p95 " + row.p95 + " ms"}
                        </span>
                        <span
                            class="mt-2 block text-xs font-medium text-primary"
                        >
                            View run →
                        </span>
                    </button>
                {/each}
            </div>
            <p class="text-xs text-muted-foreground">
                Latest matching Harbor results. Cost divides estimated training
                GPU spend by passed tests. Hosting is separate. p95 measures
                each model call.
            </p>
        </section>
    {/if}
    <section
        aria-label="Harbor training"
        class="flex flex-col gap-3 rounded-xl border bg-card p-4 text-sm"
    >
        <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="font-medium">Train on this workflow</h3>
            <span class="text-xs text-muted-foreground">
                AWS · LoRA · {environment.evidence_kind}
            </span>
        </div>
        {#if quote && epoch === studio.epoch}
            {@const r = quote.request}
            <div class="font-medium">
                {r.model} · {r.recipe.method === "grpo_env"
                    ? "Workflow RL"
                    : "Supervised"} · rank {r.recipe.lora_rank}
            </div>
            <p>
                {r.recipe.max_steps} steps · Harbor checks {environment.counts
                    .test} held-out tasks. Serving requires {Math.round(
                    r.evaluation.min_score * 100,
                )}% to pass.
            </p>
            <p class="text-muted-foreground">
                {#if r.serving_requests === 0}
                    The GPU stops after testing. Start inference later from
                    Models if the model passes.
                {:else}
                    {r.serving_requests}
                    {r.serving_requests === 1 ? "request" : "requests"} · {r.serving_seconds /
                        60} min max{quote.idle_seconds
                        ? " · stops after " +
                          quote.idle_seconds / 60 +
                          " min idle"
                        : ""}
                {/if}
            </p>
            <div class="border-t pt-3">
                Budget hold · {managedMoney(quote.compute_hold_usd)} compute + {managedMoney(
                    quote.inference_hold_usd,
                )} inference
                {#if quote.workflow?.limits_usd.archive}
                    + {managedMoney(quote.workflow.limits_usd.archive)} for archives
                {/if}
            </div>
            {#if quote.workflow}
                <RunPlan
                    customer={catalog?.customer_compute}
                    pricing={quote.training_pricing}
                    rates={quote.gpu_rates}
                    plan={quote.workflow}
                    match={quote.saved_model}
                    action={quote.next_action}
                    onreview={(run) => openManagedRun(studio, run)}
                />
            {/if}
            <details>
                <summary class="cursor-pointer text-xs text-muted-foreground">
                    POST /v1/managed-runs
                </summary>
                <pre
                    class="mt-2 max-h-52 overflow-auto text-xs">{JSON.stringify(
                        r,
                        null,
                        2,
                    )}</pre>
            </details>
            {#if quote.launch_blocked}
                <LaunchBlockers
                    first={quote.launch_blocked}
                    checks={quote.launch_blockers}
                />
                {#if fit}
                    <RequestFitAction
                        {fit}
                        count={r.serving_requests}
                        {disabled}
                        recheck={reduceRequests}
                    />
                {/if}
            {/if}
            <div class="flex gap-2">
                {#if quote.launch_blocked}
                    <Button
                        size="sm"
                        variant="outline"
                        onclick={() => review()}
                        {disabled}
                    >
                        Recheck availability
                    </Button>
                {:else}
                    <Button size="sm" onclick={start} {disabled}>
                        {busy ? "Starting…" : "Start training"}
                    </Button>
                {/if}
                <Button
                    size="sm"
                    variant="outline"
                    onclick={() => {
                        quote = null;
                        issue = "";
                    }}
                    disabled={busy}
                >
                    Back
                </Button>
            </div>
        {:else}
            <p class="text-muted-foreground">
                {environment.counts.train} to train · {environment.counts.dev} for
                development · {environment.counts.test} for the final test
            </p>
            {#if studio.managed.catalog?.save_after_evaluation}
                <AfterEvaluation
                    {requests}
                    {disabled}
                    change={(n) => (requests = n)}
                />
            {/if}
            <div class="flex flex-wrap gap-2">
                <select
                    class="min-w-0 flex-1 rounded-md border bg-background px-2 py-1"
                    aria-label="Training method and model"
                    value={choice?.method + ":" + choice?.model}
                    onchange={(event) => (selected = event.currentTarget.value)}
                    {disabled}
                >
                    {#each choices as c (c.method + c.model)}
                        <option value={c.method + ":" + c.model}>
                            {c.method === "grpo_env"
                                ? "Workflow RL"
                                : "Supervised"} · {c.model}
                        </option>
                    {/each}
                </select>
                <Button onclick={() => review()} {disabled} size="sm">
                    {busy ? "Checking…" : "Review run"}
                </Button>
            </div>
            <p class="text-xs text-muted-foreground">
                {choice?.method === "grpo_env"
                    ? "16 demonstration steps, then 16 RL steps using recorded tool results."
                    : "32 supervised steps using reviewed actions."} Harbor verifies
                the test split before serving.
            </p>
        {/if}
        {#if issue}<p role="alert" class="text-destructive">{issue}</p>{/if}
        {#if studio.managed.pending}<p role="status">
                Check your pending run in Training.
            </p>{/if}
    </section>
{/if}
