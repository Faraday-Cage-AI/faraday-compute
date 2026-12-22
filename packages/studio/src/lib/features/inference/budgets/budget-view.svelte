<!--
    @component
    One budget's review: its amounts, pause or resume, attaching it to the playground's
    endpoint, the requests still holding funds (ten visible at a time) and the audit trail. `runId`
    is set when opened from a workflow comparison.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onMount, untrack } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { budgetMoney, short, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceRequest } from "../open.ts";
    import type { InferenceBudget } from "../types.ts";
    import BudgetSessions from "./budget-sessions.svelte";
    import BudgetSummary from "./budget-summary.svelte";
    import { budgetPath, currentEndpoint } from "./budgets.ts";
    import ComparisonReturn from "./comparison-return.svelte";
    import { openAttachBudget, openBudgetState } from "./forms.ts";
    import type { BudgetEvent, BudgetHolds } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const name = untrack(() => detail.params?.name ?? "");
    const runId = untrack(() => detail.params?.runId ?? "");
    const key = untrack(() => detail.key);
    const epoch = untrack(() => studio.epoch);
    const endpoint = $derived(currentEndpoint(studio));

    let budget = $state.raw<InferenceBudget | null>(null);
    let events = $state.raw<BudgetEvent[]>([]);
    let holds = $state.raw<BudgetHolds | null>(null);
    let after = $state(0);
    // Keep the server cursor separate from the offset within the current batch.
    const pageSize = 10;
    let offset = $state(0);
    const end = $derived(Math.min(offset + pageSize, holds?.items.length ?? 0));
    let loading = $state(false);
    let failure = $state("");
    let ticket = 0;

    const current = () =>
        epoch === studio.epoch &&
        studio.connected &&
        studio.detail?.key === key;

    async function load(from: number) {
        const mine = ++ticket;
        loading = true;
        try {
            const path = budgetPath(name);
            const [b, e, h] = await Promise.all([
                studio.api<InferenceBudget>(path),
                studio.api<BudgetEvent[]>(`${path}/events`),
                studio.api<BudgetHolds>(`${path}/holds?after=${from}`),
            ]);
            if (!current() || mine !== ticket) return;
            budget = b;
            events = e;
            holds = h;
            after = from;
            offset = 0;
            failure = "";
        } catch (error) {
            if (current() && mine === ticket)
                failure =
                    error instanceof Error ? error.message : String(error);
        } finally {
            if (mine === ticket) loading = false;
        }
    }

    onMount(() => {
        void load(0);
    });
</script>

<div class="flex flex-col gap-4 text-sm">
    <ComparisonReturn {runId} />
    {#if failure}
        <Alert.Root variant="destructive">
            <Alert.Title>This budget could not be loaded.</Alert.Title>
            <Alert.Description>{failure}</Alert.Description>
        </Alert.Root>
    {/if}
    {#if !budget || !holds}
        {#if !failure}
            <div class="flex flex-col gap-2" aria-busy="true">
                <span class="sr-only">Loading budget…</span>
                <Skeleton class="h-24 w-full" />
            </div>
        {/if}
    {:else}
        {@const b = budget}
        <BudgetSummary budget={b} review={false} />
        <p class="text-xs text-muted-foreground">
            Failed calls can still hold funds. Token estimates do not release
            funds. Pausing blocks new requests. Reserved calls may finish.
        </p>
        {#if studio.workspace?.workspace_role !== "viewer"}
            <div class="flex flex-wrap gap-2">
                <Button
                    variant="outline"
                    onclick={() =>
                        openBudgetState(studio, name, !b.enabled, runId)}
                >
                    {b.enabled ? "Pause budget" : "Resume budget"}
                </Button>
                {#if endpoint && !endpoint.budget && endpoint.funding_limit !== "unavailable"}
                    {@const target = endpoint.config.name}
                    <ActionButton
                        action={() => openAttachBudget(studio, name, target)}
                    >
                        Attach to {modelLabel(target)}
                    </ActionButton>
                {/if}
            </div>
        {/if}
        <BudgetSessions {name} project={b.config.project} {current} />
        {#if b.review_required}
            <p class="font-medium text-destructive">
                {b.review_required} request(s) exceeded their reserve. Reconcile their
                charges before resuming.
            </p>
        {/if}
        <details class="text-xs text-muted-foreground">
            <summary class="cursor-pointer font-medium">
                Approval and billing scope
            </summary>
            <p class="mt-2 wrap-anywhere">Approval: {b.config.approval_ref}.</p>
            <p class="mt-1">
                This budget covers requests since attachment. It excludes other
                cloud costs. Operators record charges separately from AWS
                invoices.
            </p>
        </details>
        <section
            aria-label="Requests with held funds"
            aria-busy={loading || undefined}
            class="flex flex-col gap-2"
        >
            <h3 class="font-medium">Requests with held funds</h3>
            {#if holds.items.length}
                <Table.Root data-stacked>
                    <Table.Header>
                        <Table.Row>
                            <Table.Head>Request</Table.Head>
                            <Table.Head>Status</Table.Head>
                            <Table.Head>Held</Table.Head>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {#each holds.items.slice(offset, end) as request (request.id)}
                            {@const title = request.endpoint
                                ? modelLabel(request.endpoint)
                                : "Request"}
                            <Table.Row>
                                <Table.Cell data-wide>
                                    <div class="flex flex-col items-start">
                                        <Button
                                            variant="link"
                                            size="sm"
                                            class="h-auto max-w-full px-0 text-left wrap-anywhere whitespace-normal"
                                            aria-label={`Open request ${short(request.id)} · ${title}`}
                                            onclick={() =>
                                                openInferenceRequest(
                                                    studio,
                                                    request.id,
                                                    runId,
                                                )}
                                        >
                                            {title}
                                        </Button>
                                        <small
                                            class="text-xs text-muted-foreground"
                                        >
                                            {request.started_at
                                                ? timestamp(request.started_at)
                                                : short(request.id)}
                                        </small>
                                    </div>
                                </Table.Cell>
                                <Table.Cell data-label="Status">
                                    <StatusBadge status={request.status} />
                                </Table.Cell>
                                <Table.Cell data-label="Held">
                                    {budgetMoney(request.budget?.held_usd)}
                                </Table.Cell>
                            </Table.Row>
                        {/each}
                    </Table.Body>
                </Table.Root>
            {:else}
                <p class="text-muted-foreground">
                    No unreconciled requests on this page.
                </p>
            {/if}
            {#if after || holds.next_cursor || holds.items.length > pageSize}
                {@const next = holds.next_cursor}
                <div class="flex flex-wrap items-center justify-end gap-2">
                    {#if holds.items.length}
                        <span
                            class="mr-auto text-xs text-muted-foreground"
                            aria-live="polite"
                        >
                            {offset + 1}–{end} of {holds.items.length}{after ||
                            next
                                ? " loaded"
                                : ""}
                        </span>
                    {/if}
                    {#if after}
                        <Button
                            variant="outline"
                            disabled={loading}
                            onclick={() => load(0)}
                        >
                            First page
                        </Button>
                    {/if}
                    {#if offset}
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={loading}
                            onclick={() => (offset -= pageSize)}
                        >
                            Previous
                        </Button>
                    {/if}
                    {#if end < holds.items.length}
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={loading}
                            onclick={() => (offset += pageSize)}
                        >
                            Next
                        </Button>
                    {:else if next}
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={loading}
                            onclick={() => load(next)}
                        >
                            Next holds
                        </Button>
                    {/if}
                </div>
            {/if}
        </section>
        <div class="flex flex-col gap-1">
            <RawDetails
                value={events}
                title={`Audit trail · first ${events.length} events`}
            />
            <p class="text-xs text-muted-foreground">
                Read additional events with the API or CLI using the last
                sequence number.
            </p>
        </div>
    {/if}
</div>
