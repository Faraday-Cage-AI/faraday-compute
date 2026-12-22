<!--
    @component
    The latest ten request records for the chosen model, metadata only. Missing usage and
    cost stay "Unknown". A row opens the request's record.
-->
<script lang="ts">
    import { openManagedRun } from "#lib/features/training/open.ts";
    import {
        modelLabels,
        servingRun,
    } from "#lib/features/inference/model-labels.ts";
    import RefreshCwIcon from "@lucide/svelte/icons/refresh-cw";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { short, timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceRequest } from "../open.ts";
    import { refreshInference } from "../state.ts";
    import type { InferenceEndpoint } from "../types.ts";
    import {
        inferenceCost,
        inferenceSeconds,
        recentInferenceRequests,
    } from "./playground.ts";

    let { endpoint }: { endpoint: InferenceEndpoint | undefined } = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const rows = $derived(recentInferenceRequests(studio, endpoint));
</script>

<Card.Root size="sm">
    <Card.Header>
        <Card.Title><h2>Recent requests</h2></Card.Title>
        <Card.Action>
            <ActionButton
                variant="ghost"
                size="sm"
                action={() => refreshInference(studio)}
            >
                <RefreshCwIcon data-icon="inline-start" />
                Refresh
            </ActionButton>
        </Card.Action>
    </Card.Header>
    <Card.Content>
        {#if rows.length}
            <Table.Root data-stacked>
                <Table.Header>
                    <Table.Row>
                        <Table.Head>Request</Table.Head>
                        <Table.Head>Status</Table.Head>
                        <Table.Head>Time</Table.Head>
                        <Table.Head>Tokens</Table.Head>
                        <Table.Head>Cost</Table.Head>
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {#each rows as r (r.id)}
                        {@const title = modelLabel(r.endpoint)}
                        {@const session = servingRun(studio, r.endpoint)}
                        <Table.Row>
                            <Table.Cell data-wide>
                                <div class="flex flex-col items-start">
                                    <Button
                                        variant="link"
                                        size="sm"
                                        class="h-auto max-w-full px-0 text-left wrap-anywhere whitespace-normal"
                                        aria-label={`Open request ${short(r.id)} · ${title}`}
                                        onclick={() =>
                                            openInferenceRequest(studio, r.id)}
                                    >
                                        {title}
                                    </Button>
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {typeof r.started_at === "string"
                                            ? timestamp(r.started_at)
                                            : short(r.id)}
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell data-label="Status">
                                <StatusBadge status={r.status} />
                            </Table.Cell>
                            <Table.Cell data-label="Time">
                                {inferenceSeconds(r.elapsed_ms)}
                            </Table.Cell>
                            <Table.Cell data-label="Tokens">
                                {r.usage?.total_tokens ?? "Unknown"}
                            </Table.Cell>
                            <Table.Cell data-label="Cost">
                                {#if session && r.estimated_token_cost_usd == null}
                                    <Button
                                        variant="link"
                                        size="sm"
                                        class="h-auto px-0"
                                        onclick={() =>
                                            openManagedRun(
                                                studio,
                                                session,
                                                "charges",
                                            )}
                                    >
                                        Session costs
                                    </Button>
                                {:else}
                                    {inferenceCost(
                                        r.estimated_token_cost_usd,
                                    )}{r.estimated_token_cost_usd != null
                                        ? " est."
                                        : ""}
                                {/if}
                            </Table.Cell>
                        </Table.Row>
                    {/each}
                </Table.Body>
            </Table.Root>
        {:else}
            <p class="text-sm text-muted-foreground">
                No requests yet. This history contains metadata. Opt-in content
                appears in the trace inbox.
            </p>
        {/if}
    </Card.Content>
</Card.Root>
