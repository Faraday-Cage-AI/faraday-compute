<!--
    @component
    A request's metadata, opened from recent requests, "Check request" or a workflow
    comparison. Conversation text is never stored. While the request is pending it offers
    "Check again"; once the interrupted attempt it names has settled, or this instance has
    no record of it, it offers "Allow a new request". Reading it never retries anything.
-->
<script lang="ts">
    import { onMount, untrack } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { openEnvironmentReport } from "#lib/features/environments/open.ts";
    import { short } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { servingRun } from "../model-labels.ts";
    import ChargeDetails from "../budgets/charge-details.svelte";
    import {
        allowNewInferenceRequest,
        checkInferenceRequest,
        inferenceMetrics,
        type RequestCheck,
    } from "./playground.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const id = untrack(() => detail.params?.id ?? "");
    const runId = untrack(() => detail.params?.runId ?? "");
    const key = untrack(() => detail.key);
    const epoch = untrack(() => studio.epoch);

    let result = $state.raw<RequestCheck | null>(null);
    let failure = $state("");

    const current = () =>
        epoch === studio.epoch &&
        studio.connected &&
        studio.detail?.key === key;

    async function load() {
        try {
            const checked = await checkInferenceRequest(studio, id);
            if (!current()) return;
            failure = "";
            result = checked;
            if (checked.missing)
                studio.retitleDetail(
                    key,
                    "Request not recorded",
                    "Checked this instance",
                );
            else
                studio.retitleDetail(
                    key,
                    `Request ${short(id)}`,
                    "Metadata only",
                );
        } catch (error) {
            if (current())
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }

    onMount(() => {
        void load();
    });
</script>

<div class="flex flex-col gap-4 text-sm">
    {#if runId}
        <div>
            <Button
                variant="outline"
                onclick={() => openEnvironmentReport(studio, runId)}
            >
                Back to comparison
            </Button>
        </div>
    {/if}
    {#if failure}
        <Alert.Root variant="destructive">
            <Alert.Title>{failure}</Alert.Title>
        </Alert.Root>
    {/if}
    {#if !result}
        {#if !failure}
            <div class="flex flex-col gap-2" aria-busy="true">
                <span class="sr-only">Loading request…</span>
                <Skeleton class="h-5 w-32" />
                <Skeleton class="h-16 w-full" />
            </div>
        {/if}
    {:else if result.missing}
        <p>
            No record is available for {id}. This check cannot rule out a
            request still arriving or a provider charge. A new attempt uses a
            new ID and can incur another charge.
        </p>
        <div>
            <Button onclick={() => allowNewInferenceRequest(studio)}>
                Allow a new request
            </Button>
        </div>
    {:else}
        {@const record = result.record}
        <div><StatusBadge status={record.status} /></div>
        <div class="flex flex-wrap gap-x-3 gap-y-1 text-muted-foreground">
            {#each inferenceMetrics(record, Boolean(servingRun(studio, record.endpoint))) as metric (metric)}
                <span>{metric}</span>
            {/each}
        </div>
        <p>
            Conversation text is not stored. A completed record cannot replay a
            lost answer. Pending calls need operator review if the runner has
            stopped.
        </p>
        {#if record.status === "pending"}
            <div>
                <ActionButton variant="outline" action={load}>
                    Check again
                </ActionButton>
            </div>
        {/if}
        {#if result.retry}
            <p>
                A new request can incur another charge. The partial reply is
                kept only in this tab and is not added to the conversation sent
                to the model.
            </p>
            <div>
                <Button onclick={() => allowNewInferenceRequest(studio)}>
                    Allow a new request
                </Button>
            </div>
        {/if}
        <ChargeDetails {record} {runId} />
        <RawDetails value={record} title="Request metadata" />
    {/if}
</div>
