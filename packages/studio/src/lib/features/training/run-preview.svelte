<!--
    @component
    "Check run & view API request": prepares the run on the server, which reserves
    nothing and uses no GPU time, and shows the exact request Studio would send, with the
    same run ID. Any change to the form clears the result, and a reply for older values is
    dropped. "Copy JSON" copies only a preview that still matches the form.
-->
<script lang="ts">
    import RunPlan from "#lib/features/training/run-plan.svelte";
    import type {
        CapacityBlock,
        ManagedWorkflow,
        SavedModelMatch,
        ManagedCatalog,
    } from "./types.ts";
    import { untrack } from "svelte";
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
    import { managedMoney, trainingProfile } from "./managed.ts";
    import type { RunFormContext } from "./run-form.ts";
    import { managedRunRequest } from "./run-request.ts";

    interface Props {
        values: FormValues;
        context: RunFormContext;
    }

    let { values, context }: Props = $props();

    const studio = useStudio();
    const idle = "Checking a run uses no GPU time.";
    const request = studio.form;

    let section = $state<HTMLElement>();
    let preview = $state("");
    let plan = $state<ManagedWorkflow>();
    let match = $state<SavedModelMatch>();
    let action = $state<string>();
    let status = $state(idle);
    let blocked = $state<{ first: CapacityBlock; checks?: CapacityBlock[] }>();
    let checking = $state(false);
    let revision = 0;

    function clear() {
        revision++;
        plan = undefined;
        match = undefined;
        action = undefined;
        context.setReview(false);
        preview = "";
        status = idle;
        blocked = undefined;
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
        );
    }

    async function check() {
        clear();
        const form = section?.closest("form");
        if (!form || !form.reportValidity()) return;
        const ticket = revision;
        const active = () =>
            ticket === revision &&
            studio.epoch === context.epoch &&
            studio.connected &&
            studio.form === request;
        checking = true;
        context.setReview(true);
        status = "Checking data and allowances…";
        try {
            const sent = body(form);
            const result = await studio.post<{
                reserved?: boolean;
                raw_order_review?: { min_score: number | null };
                profile_sha256?: string;
                workflow?: ManagedWorkflow;
                saved_model?: SavedModelMatch;
                launch_blocked?: CapacityBlock;
                launch_blockers?: CapacityBlock[];
                allowances?: Pick<
                    ManagedCatalog,
                    | "compute_allowance"
                    | "compute_holds"
                    | "inference_allowance"
                >;
                next_action?: string;
                request?: { id?: string; instance_type?: string };
                training_file?: string;
                compute_hold_usd?: string;
                inference_hold_usd?: string;
            } | null>("/v1/managed-runs/prepare?include_blocked=true", sent);
            if (!active()) return;
            if (
                result?.reserved !== false ||
                result.request?.id !== context.id ||
                result.request.instance_type !== sent.instance_type
            )
                throw new Error("Check the run again.");
            trainingProfile(context.catalog, result);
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
            match = result.saved_model;
            action = result.next_action;
            if (result.launch_blocked) {
                blocked = {
                    first: result.launch_blocked,
                    checks: result.launch_blockers,
                };
                return;
            }
            if (result.raw_order_review?.min_score === null) {
                status =
                    "Training is blocked until the workspace operator sets a minimum score for raw orders. Nothing reserved.";
                return;
            }
            context.setReview(false, plan?.version_sha256);
            preview = JSON.stringify(sent, null, 2);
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

    async function copy() {
        const form = section?.closest("form");
        if (
            !preview ||
            !form ||
            studio.epoch !== context.epoch ||
            !studio.connected ||
            preview !== JSON.stringify(body(form), null, 2)
        ) {
            clear();
            return;
        }
        try {
            await copyText(studio, preview, "Run JSON copied");
        } catch {
            studio.notify("Select the JSON to copy it manually.", true);
        }
    }
</script>

<section
    bind:this={section}
    aria-label="API request"
    class="flex flex-col gap-2 text-sm"
>
    <div class="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" disabled={checking} onclick={check}>
            Check run &amp; view API request
        </Button>
        {#if preview}
            <Button variant="ghost" size="sm" onclick={copy}>Copy JSON</Button>
        {/if}
    </div>
    {#if plan}<RunPlan
            {plan}
            {action}
            {match}
            onleave={() => {
                if (request) studio.closeForm(request);
            }}
        />{/if}
    {#if blocked}
        <LaunchBlockers {...blocked} />
    {:else}
        <small role="status" class="text-xs text-muted-foreground">
            {status}
        </small>
    {/if}
    {#if preview}
        <div class="flex flex-col gap-1">
            <code class="text-xs">POST /v1/managed-runs</code>
            <CodeBlock code={preview} />
        </div>
    {/if}
</section>
