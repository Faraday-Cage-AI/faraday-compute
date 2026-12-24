<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { resolveReview } from "./mcp-review.ts";
    import { quotePricesMatch } from "./gpu.ts";
    import {
        managedMoney,
        submitManagedRun,
        trainingProfile,
    } from "./managed.ts";
    import { openManagedRun } from "./open.ts";
    import LaunchBlockers from "./launch-blockers.svelte";
    import RunPlan from "./run-plan.svelte";
    import type {
        ManagedCatalog,
        ManagedComputeRate,
        ManagedWorkflow,
        CapacityBlock,
        ManagedSubmission,
    } from "./types.ts";
    import type { TrainingPricing } from "./training-pricing.ts";

    let { fragment }: { fragment: string } = $props();
    const studio = useStudio();
    interface Preview {
        request: ManagedSubmission & {
            source: { kind: string; id: string };
            model: string;
            recipe: {
                method: string;
                lora_rank: number;
                max_steps: number;
                order_balance?: string;
            };
            evaluation: { max_samples: number };
            serving_requests: number;
        };
        reserved: boolean;
        saved_model?: unknown;
        data_origin?: string;
        counts?: { test?: number };
        profile_sha256: string;
        workflow: ManagedWorkflow;
        raw_order_review?: { min_score: number | null };
        customer_compute?: ManagedCatalog["customer_compute"];
        gpu_rates?: ManagedComputeRate["gpu_rates"];
        training_pricing?: TrainingPricing;
        launch_blocked?: CapacityBlock;
        launch_blockers?: CapacityBlock[];
        next_action: string;
    }
    let quote = $state<Preview>();
    let label = $state("");
    let busy = $state(false);
    let issue = $state("");
    let dismissed = $state(false);
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    const available = $derived(
        studio.connected &&
            (studio.workspace?.workspace_role === "operator" ||
                studio.workspace?.workspace_role === "admin") &&
            studio.managed.catalog?.available &&
            !studio.managed.pending &&
            !studio.managed.refreshingProfile,
    );
    const changed =
        "This review no longer matches the workspace. Request a fresh quote.";
    const requiresScore = $derived(
        quote?.workflow.raw_order_check &&
            (quote.raw_order_review?.min_score == null ||
                quote.workflow.minimum == null),
    );
    const ready = $derived(
        quote &&
            !quote.launch_blocked &&
            !quote.launch_blockers?.length &&
            !requiresScore &&
            ["approve_training", "approve_training_and_serving"].includes(
                quote.next_action,
            ),
    );

    // Following a link is inert. A click requests only an unreserved preview.
    async function check() {
        if (!available || busy) return;
        const epoch = studio.epoch;
        issue = "";
        busy = true;
        quote = undefined;
        try {
            const plan = await resolveReview(studio, fragment);
            if (!alive || studio.epoch !== epoch || !available) return;
            if (!plan) throw new Error(changed);
            const result = await studio.api<Preview>(
                "/v1/managed-runs/prepare?include_blocked=true",
                {
                    method: "POST",
                    body: JSON.stringify(plan.body),
                    headers: {
                        "X-Faraday-Profile-SHA256": plan.profile,
                        "X-Faraday-Workflow-SHA256": plan.version,
                    },
                },
            );
            if (!alive || studio.epoch !== epoch || !available) return;
            if (
                result?.reserved !== false ||
                result.workflow?.version_sha256 !== plan.version ||
                result.workflow.profile_sha256 !== plan.profile ||
                result.workflow.engine !== "text" ||
                result.workflow.model_sha256 !== plan.modelSHA ||
                result.workflow.raw_order_check !==
                    (result.raw_order_review != null) ||
                (result.raw_order_review != null &&
                    result.raw_order_review.min_score !==
                        result.workflow.minimum) ||
                result.request.instance_type != null ||
                (result.request.capacity_retry_usd !== undefined) !==
                    plan.withRetry ||
                result.request.capacity_retry_usd !==
                    result.workflow.limits_usd.capacity_retry ||
                (plan.expectedRequests !== undefined &&
                    result.request.serving_requests !==
                        plan.expectedRequests) ||
                (plan.withRetry &&
                    (result.request.recipe.method !== "sft" ||
                        result.data_origin !== "synthetic" ||
                        (result.workflow.raw_order_check &&
                            (result.workflow.minimum == null ||
                                result.workflow.metric !== "exact_match")) ||
                        !!result.customer_compute ||
                        !/^\d+\.\d{6}$/.test(
                            result.workflow.limits_usd.capacity_retry ?? "",
                        ))) ||
                trainingProfile(studio.managed.catalog, result) !==
                    plan.profile ||
                !quotePricesMatch(studio.managed.catalog, result) ||
                result.request.id !== plan.body.id ||
                result.request.source.kind !== "datasets" ||
                result.request.source.id !== plan.body.dataset ||
                result.request.model !== plan.body.model ||
                result.request.serving_requests !==
                    result.workflow.serving_requests ||
                !["sft", "dpo"].includes(result.request.recipe.method)
            )
                throw new Error(changed);
            if (result.saved_model)
                throw new Error(
                    "A matching model is now available. Check Models before training again.",
                );
            label = plan.label;
            quote = result;
        } catch (e) {
            if (alive && studio.epoch === epoch)
                issue = e instanceof Error ? e.message : changed;
        } finally {
            busy = false;
        }
    }
    async function start() {
        if (!available || !ready || busy || !quote) return;
        const approved = quote;
        const epoch = studio.epoch;
        busy = true;
        try {
            trainingProfile(studio.managed.catalog, approved);
            if (!quotePricesMatch(studio.managed.catalog, approved))
                throw new Error(changed);
            const run = await submitManagedRun(
                studio,
                approved.request,
                undefined,
                approved.profile_sha256,
                approved.workflow.version_sha256,
            );
            if (!alive || studio.epoch !== epoch) return;
            dismissed = true;
            if (run) openManagedRun(studio, run);
        } catch (e) {
            quote = undefined;
            if (alive && studio.epoch === epoch)
                issue = e instanceof Error ? e.message : changed;
        } finally {
            busy = false;
        }
    }
</script>

{#if !dismissed}
    <section
        aria-label="Training review"
        class="space-y-3 rounded-xl border bg-card p-4 text-sm"
    >
        <div class="flex flex-wrap items-center justify-between gap-2">
            <h2 class="font-semibold">Training request from MCP</h2>
            <Button
                variant="ghost"
                size="sm"
                disabled={busy}
                onclick={() => (dismissed = true)}
            >
                Dismiss
            </Button>
        </div>
        {#if quote}
            <p class="break-words">
                <strong>{label}</strong> · {quote.request.model} · {quote.request.recipe.method.toUpperCase()}
                · LoRA rank {quote.request.recipe.lora_rank} · {quote.request
                    .recipe.max_steps} steps
            </p>
            {@const max = quote.request.evaluation.max_samples}
            {@const total = quote.counts?.test}
            <p>
                {total === undefined
                    ? `Up to ${max} test cases`
                    : `${Math.min(total, max)} of ${total} test cases`}
                · {quote.request.serving_requests} inference requests
                {#if quote.request.recipe.order_balance}
                    · Stock balance included{/if}
            </p>
            {#if quote.workflow.limits_usd.capacity_retry}
                <p>
                    Includes up to {managedMoney(
                        quote.workflow.limits_usd.capacity_retry,
                    )} for one AWS capacity retry from saved weights.
                    {#if !quote.request.serving_requests}
                        Inference stays off.
                    {/if}
                </p>
            {/if}
            <RunPlan
                plan={quote.workflow}
                action={quote.next_action}
                pricing={quote.training_pricing}
                rates={quote.gpu_rates}
                customer={quote.customer_compute}
            />
            {#if quote.launch_blocked}
                <LaunchBlockers
                    first={quote.launch_blocked}
                    checks={quote.launch_blockers}
                />
            {/if}
            {#if requiresScore}
                <p role="status">
                    The operator needs to set the minimum raw order score. No
                    funds reserved.
                </p>
            {:else if quote.workflow.raw_order_check && quote.workflow.minimum}
                <p>
                    Requires {Number(
                        (quote.workflow.minimum * 100).toFixed(2),
                    )}% and zero unsafe shipments.
                </p>
            {/if}
        {:else}
            <p class="text-muted-foreground">
                Check the dataset, GPU prices and current budget. This step
                reserves nothing.
            </p>
        {/if}
        {#if issue}<p role="alert">{issue}</p>{/if}
        {#if ready && quote}
            <Button disabled={busy || !available} onclick={start}>
                Start run · {managedMoney(quote.workflow.limits_usd.combined)} maximum
                hold
            </Button>
        {:else}
            <Button disabled={busy || !available} onclick={check}>
                {busy ? "Checking…" : "Review run"}
            </Button>
        {/if}
    </section>
{/if}
