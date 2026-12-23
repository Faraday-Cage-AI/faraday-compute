<!--
    @component
    "Check run & view API request": prepares the run on the server, which reserves
    nothing and uses no GPU time, and shows the exact request Studio would send, with the
    same run ID. Any change to the form clears the result, and a reply for older values is
    dropped. "Copy JSON" copies only a preview that still matches the form.
-->
<script lang="ts">
    import type { TrainingPricing } from "./training-pricing.ts";
    import RunPlan from "#lib/features/training/run-plan.svelte";
    import CapacityRetryChoice from "./capacity-retry.svelte";
    import { checkedRetry, type CapacityRetry } from "./capacity-retry.ts";
    import type {
        CapacityBlock,
        ManagedWorkflow,
        SavedModelMatch,
        ManagedCatalog,
        ManagedComputeRate,
    } from "./types.ts";
    import { tick, untrack } from "svelte";
    import RequestFitAction from "./request-fit.svelte";
    import { checkedFit, type RequestFit } from "./request-fit.ts";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import {
        parseFields,
        resolveFields,
        type FormValues,
    } from "#lib/forms/index.ts";
    import LaunchBlockers from "#lib/features/training/launch-blockers.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { quotePricesMatch } from "./gpu.ts";
    import { reviewedSamples } from "./samples.ts";
    import { managedMoney, trainingProfile } from "./managed.ts";
    import type { RunFormContext } from "./run-form.ts";
    import { managedRunRequest, type ManagedRunBody } from "./run-request.ts";
    import { runPath, matchesDraft, runCommands } from "./run-api.ts";
    import { workspacePath } from "#lib/api/fetch.ts";
    import type { LearningDraft } from "./types.ts";

    interface Props {
        values: FormValues;
        context: RunFormContext;
    }

    let { values, context }: Props = $props();

    const studio = useStudio();
    const idle = $derived(
        context.catalog.customer_compute &&
            context.catalog.compute_rate?.gpu_rates
            ? "Check the run to confirm GPU prices before starting. This uses no GPU time."
            : "Checking a run uses no GPU time.",
    );
    const request = studio.form;
    const workspace = studio.workspaceId;
    const path = $derived(runPath(context.draft));

    let section = $state<HTMLElement>();
    let preview = $state("");
    let commands = $state("");
    let plan = $state<ManagedWorkflow>();
    let offer = $state.raw<CapacityRetry>();
    let selectedCost = $state<string>();
    let base: ManagedWorkflow | undefined;
    let reviewedBody: ManagedRunBody;
    let reviewedPin: string | undefined;
    let match = $state<SavedModelMatch>();
    let action = $state<string>();
    let status = $state("");
    let pricing = $state<TrainingPricing>();
    let rates = $state<ManagedComputeRate["gpu_rates"]>();
    let blocked = $state<{ first: CapacityBlock; checks?: CapacityBlock[] }>();
    let fit = $state<RequestFit>();
    let checking = $state(false);
    let revision = 0;

    function clear() {
        revision++;
        plan = undefined;
        offer = undefined;
        selectedCost = undefined;
        match = undefined;
        action = undefined;
        context.setReview(false);
        preview = "";
        commands = "";
        status = "";
        pricing = undefined;
        rates = undefined;
        blocked = undefined;
        fit = undefined;
        checking = false;
    }

    // Any change to the values invalidates a shown or pending preview.
    $effect(() => {
        JSON.stringify(values);
        untrack(clear);
    });

    function body(form: HTMLFormElement) {
        const fields = resolveFields(context.fields, values, context.update);
        const disabled = (name: string) => {
            const item = form.elements.namedItem(name);
            return Boolean(
                item &&
                "disabled" in item &&
                (item as HTMLInputElement).disabled,
            );
        };
        return managedRunRequest(
            parseFields(new FormData(form), fields, disabled),
            context.id,
            context.draft,
        );
    }

    function withChoice(sent: ManagedRunBody) {
        return selectedCost
            ? { ...sent, capacity_retry_usd: selectedCost }
            : sent;
    }

    function choose(enabled: boolean) {
        selectedCost = enabled ? offer?.max_serving_usd : undefined;
        plan = selectedCost ? offer?.workflow : base;
        const sent = withChoice(reviewedBody);
        commands =
            reviewedPin && plan?.version_sha256
                ? runCommands(
                      workspace,
                      context.draft,
                      sent,
                      reviewedPin,
                      plan.version_sha256,
                  )
                : "";
        context.setReview(false, plan?.version_sha256, selectedCost);
        preview = JSON.stringify(sent, null, 2);
    }

    async function reduceRequests() {
        const live = studio.form?.state?.values;
        const form = section?.closest("form");
        if (
            !live ||
            live !== values ||
            !fit ||
            !form ||
            checking ||
            studio.form !== request ||
            studio.epoch !== context.epoch ||
            !studio.connected ||
            studio.workspaceId !== workspace ||
            live.serving_requests !== plan?.serving_requests
        )
            return;
        const count = fit.serving_requests;
        const expected = { ...body(form), serving_requests: count };
        live.serving_requests = count;
        // Let the normal edit invalidate the old plan and update the input first.
        await tick();
        if (
            studio.form !== request ||
            studio.epoch !== context.epoch ||
            !studio.connected ||
            studio.workspaceId !== workspace ||
            checking ||
            live.serving_requests !== count
        )
            return;
        await check(expected);
    }

    async function check(expected?: ManagedRunBody) {
        clear();
        const form = section?.closest("form");
        if (!form || !form.reportValidity()) return;
        const ticket = revision;
        const active = () =>
            ticket === revision &&
            studio.epoch === context.epoch &&
            studio.connected &&
            studio.workspaceId === workspace &&
            studio.form === request;
        checking = true;
        context.setReview(true);
        status = "Checking data and allowances…";
        try {
            const sent = body(form);
            if (expected && JSON.stringify(sent) !== JSON.stringify(expected))
                throw new Error("The form changed. Check the run again.");
            const pin = trainingProfile(context.catalog);
            const result = await studio.api<{
                reserved?: boolean;
                raw_order_review?: { min_score: number | null };
                profile_sha256?: string;
                workflow?: ManagedWorkflow;
                capacity_retry?: CapacityRetry;
                training_pricing?: TrainingPricing;
                gpu_rates?: ManagedComputeRate["gpu_rates"];
                saved_model?: SavedModelMatch;
                launch_blocked?: CapacityBlock;
                launch_blockers?: CapacityBlock[];
                request_fit?: RequestFit;
                allowances?: Pick<
                    ManagedCatalog,
                    | "compute_allowance"
                    | "compute_holds"
                    | "inference_allowance"
                >;
                next_action?: string;
                request?: Partial<ManagedRunBody>;
                learning_draft?: Pick<
                    LearningDraft,
                    "id" | "digest" | "revision"
                >;
                training_file?: string;
                compute_hold_usd?: string;
                inference_hold_usd?: string;
            } | null>(
                path +
                    "/prepare?include_blocked=true" +
                    (context.draft ? "" : "&include_capacity_retry=true"),
                {
                    method: "POST",
                    body: JSON.stringify(sent),
                    headers: pin ? { "X-Faraday-Profile-SHA256": pin } : {},
                },
            );
            if (!active()) return;
            if (
                result?.reserved !== false ||
                result.request?.id !== context.id ||
                result.request.capacity_retry_usd !== undefined ||
                result.workflow?.limits_usd?.capacity_retry !== undefined ||
                result.request.instance_type !== sent.instance_type ||
                result.request.recipe?.sample_every_steps !==
                    sent.recipe.sample_every_steps ||
                !reviewedSamples(
                    result.workflow,
                    sent.recipe.sample_every_steps,
                    context.draft?.spec.max_steps ?? sent.recipe.max_steps,
                ) ||
                result.request.serving_requests !== sent.serving_requests ||
                (expected &&
                    (result.workflow?.serving_requests !==
                        sent.serving_requests ||
                        !result.workflow?.version_sha256))
            )
                throw new Error("Check the run again.");
            trainingProfile(context.catalog, result);
            if (!quotePricesMatch(context.catalog, result))
                throw new Error(
                    "GPU prices changed. Refresh Training and reopen this form to review the current prices.",
                );
            if (
                context.draft &&
                (!matchesDraft(
                    context.draft,
                    sent,
                    result.learning_draft,
                    result.request,
                ) ||
                    !pin ||
                    !result.workflow?.version_sha256)
            )
                throw new Error(
                    "This draft no longer matches. Reopen it to review the current version.",
                );
            // Refresh only balances from this review. Keep the original profile
            // and every field the operator selected when opening the form.
            const balances = result.allowances;
            if (balances?.compute_allowance && balances.compute_holds) {
                context.catalog.compute_allowance = balances.compute_allowance;
                context.catalog.compute_holds = balances.compute_holds;
                context.catalog.inference_allowance =
                    balances.inference_allowance;
            }
            plan = result.workflow;
            pricing = result.training_pricing;
            rates = result.gpu_rates;
            match = result.saved_model;
            action = result.next_action;
            if (result.launch_blocked) {
                blocked = {
                    first: result.launch_blocked,
                    checks: result.launch_blockers,
                };
                fit = checkedFit(
                    result.request_fit,
                    plan,
                    sent.serving_requests,
                    result.launch_blockers,
                    !!context.catalog.save_after_evaluation,
                );
                return;
            }
            if (result.raw_order_review?.min_score === null) {
                status =
                    "Training is blocked until the workspace operator sets a minimum score for raw orders. Nothing reserved.";
                return;
            }
            reviewedBody = sent;
            reviewedPin = pin;
            base = result.workflow;
            if (
                !context.draft &&
                !context.catalog.customer_compute &&
                sent.recipe.method === "sft"
            )
                offer = checkedRetry(
                    base,
                    result.capacity_retry,
                    sent.serving_requests,
                );
            choose(false);
            status =
                `${result.training_file} · ${managedMoney(result.compute_hold_usd)} compute · ` +
                `up to ${managedMoney(result.inference_hold_usd)} in requests` +
                (plan?.limits_usd.archive
                    ? ` · ${managedMoney(plan.limits_usd.archive)} for archives`
                    : "") +
                ". Nothing reserved.";
            if (result.raw_order_review) {
                status +=
                    " Raw orders require at least " +
                    Number(
                        (result.raw_order_review.min_score * 100).toFixed(2),
                    ) +
                    "% with no unsafe shipments.";
            }
        } catch (error) {
            if (active())
                status = error instanceof Error ? error.message : String(error);
        } finally {
            if (active()) checking = false;
        }
    }

    async function copy(shell = false) {
        const form = section?.closest("form");
        if (
            !preview ||
            (shell && !commands) ||
            studio.form !== request ||
            studio.workspaceId !== workspace ||
            !form ||
            studio.epoch !== context.epoch ||
            !studio.connected ||
            preview !== JSON.stringify(withChoice(body(form)), null, 2)
        ) {
            clear();
            return;
        }
        try {
            await copyText(
                studio,
                shell ? commands : preview,
                shell ? "API commands copied" : "Run JSON copied",
            );
        } catch {
            studio.notify("Select the text to copy it manually.", true);
        }
    }
</script>

<section
    bind:this={section}
    aria-label="API request"
    class="flex flex-col gap-2 text-sm"
>
    <div class="flex flex-wrap gap-2">
        <Button
            variant="outline"
            size="sm"
            type="button"
            disabled={checking}
            onclick={() => check()}
        >
            Check run &amp; view API request
        </Button>
        {#if preview}
            <Button variant="ghost" size="sm" onclick={() => copy()}>
                Copy JSON
            </Button>
        {/if}
    </div>
    {#if plan?.development_samples}
        {@const checks = plan.development_samples}
        <section
            aria-label="Development check plan"
            class="grid min-w-0 gap-1 rounded-lg border p-3"
        >
            <p class="font-medium">
                {checks.prompts} development {checks.prompts === 1
                    ? "prompt"
                    : "prompts"} · Steps {checks.steps.join(", ")}
            </p>
            <p>
                Up to {checks.max_new_tokens} tokens per answer, {checks.max_output_tokens}
                total. Uses extra time inside the training limit. No extra GPU or
                inference requests.
            </p>
            <p class="text-xs text-muted-foreground">
                {checks.delivery === "after_training"
                    ? "Results arrive after training."
                    : "Results appear during training."} Only the final evaluation
                decides whether the model passes.
            </p>
        </section>
    {/if}
    {#if offer && preview}
        <CapacityRetryChoice
            {offer}
            checked={!!selectedCost}
            onchange={choose}
        />
    {/if}
    {#if plan}<RunPlan
            customer={context.catalog?.customer_compute}
            {rates}
            {pricing}
            instance={typeof values.instance_type === "string"
                ? values.instance_type
                : undefined}
            {plan}
            {action}
            {match}
            onleave={() => {
                if (request) studio.closeForm(request);
            }}
        />{/if}
    {#if blocked}
        <LaunchBlockers {...blocked} />
        {#if fit && plan}
            <RequestFitAction
                {fit}
                count={plan.serving_requests}
                recheck={reduceRequests}
            />
        {/if}
    {:else}
        <small role="status" class="text-xs text-muted-foreground">
            {status || idle}
        </small>
    {/if}
    {#if preview}
        <div class="flex flex-col gap-1">
            <code class="text-xs break-all">
                POST {workspacePath(workspace, path)}
            </code>
            <CodeBlock code={preview} class="max-h-52" />
            {#if commands}
                <details class="min-w-0 rounded-lg border p-3">
                    <summary class="cursor-pointer font-medium">
                        Run from your terminal
                    </summary>
                    <div class="mt-2 flex flex-col items-start gap-2">
                        <p class="text-xs text-muted-foreground">
                            Set <code>FARADAY_URL</code> and
                            <code>FARADAY_API_TOKEN</code>
                            in Bash or Zsh. Paste once, then run
                            <code>faraday_run check</code>. Use
                            <code>faraday_run start</code> to reserve compute.
                        </p>
                        <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            onclick={() => copy(true)}
                        >
                            Copy API commands
                        </Button>
                        <CodeBlock
                            code={commands}
                            class="max-h-52 max-w-full"
                        />
                    </div>
                </details>
            {/if}
        </div>
    {/if}
</section>
