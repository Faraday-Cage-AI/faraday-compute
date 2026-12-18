<!--
    @component
    Who may call models: application credentials and teammate chat access, with their
    allowances and expiry.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { budgetMoney, date, short } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        newInferenceApplication,
        openInferenceApplication,
        revokeInferenceAccess,
    } from "./access.ts";
    import type { InferenceGrants } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;

    let records = $state<InferenceGrants | null>(null);
    let error = $state("");

    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    async function load() {
        const loaded = await studio.api<InferenceGrants>(
            "/v1/inference/credentials",
        );
        if (!current()) return;
        records = loaded;
        studio.selected = { type: "inference-applications" };
    }

    onMount(() => {
        studio.retitleDetail(detail.key, "Model access");
        load().catch((reason: unknown) => {
            if (current())
                error =
                    reason instanceof Error ? reason.message : String(reason);
        });
    });
</script>

<div class="flex flex-col gap-4">
    <div class="flex flex-wrap gap-2">
        {#if studio.session?.method === "cloudflare_access"}
            <Button
                variant="outline"
                onclick={() => newInferenceApplication(studio, null, true)}
            >
                Add teammate
            </Button>
        {/if}
        <Button onclick={() => newInferenceApplication(studio)}>
            <PlusIcon data-icon="inline-start" />
            Connect an application
        </Button>
        <ActionButton variant="ghost" action={load}>Refresh</ActionButton>
    </div>
    {#if error}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>Model access could not be loaded.</Alert.Title>
            <Alert.Description>{error}</Alert.Description>
        </Alert.Root>
    {:else if !records}
        <div class="flex flex-col gap-2" aria-busy="true">
            <Skeleton class="h-9 w-full" />
            <Skeleton class="h-9 w-full" />
        </div>
    {:else}
        {#each records.errors as damaged (damaged.id)}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Title>
                    A policy or accounting check failed for {short(damaged.id)}.
                </Alert.Title>
                <Alert.Description>
                    <Button
                        variant="link"
                        class="h-auto p-0"
                        onclick={() =>
                            revokeInferenceAccess(studio, damaged.id)}
                    >
                        Revoke access
                    </Button>
                </Alert.Description>
            </Alert.Root>
        {/each}
        {#if records.items.length}
            <Table.Root data-stacked>
                <Table.Header>
                    <Table.Row>
                        <Table.Head>Name</Table.Head>
                        <Table.Head>Models</Table.Head>
                        <Table.Head>Allowance</Table.Head>
                        <Table.Head>Expires</Table.Head>
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {#each records.items as record (record.id)}
                        <Table.Row>
                            <Table.Cell data-wide>
                                <div class="flex flex-col items-start">
                                    <Button
                                        variant="link"
                                        class="h-auto p-0"
                                        onclick={() =>
                                            openInferenceApplication(
                                                studio,
                                                record,
                                            )}
                                    >
                                        {record.name}
                                    </Button>
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {record.member_email || record.project}
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell data-label="Models">
                                <div class="flex flex-col items-start gap-1">
                                    <StatusBadge status={record.status} />
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {record.models
                                            .map((model) => model.endpoint)
                                            .join(", ")}
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell data-label="Allowance">
                                <div class="flex flex-col">
                                    <span>
                                        {record.used} / {record.max_requests}
                                    </span>
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {budgetMoney(record.available_usd)} available
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell data-label="Expires">
                                {date(record.expires_at)}
                            </Table.Cell>
                        </Table.Row>
                    {/each}
                </Table.Body>
            </Table.Root>
        {:else}
            <EmptyState
                title="No access granted"
                description="Choose who can use a model and set a limit."
            />
        {/if}
    {/if}
    <p class="text-xs text-muted-foreground">
        Inference credentials can call approved models and read their own
        request status. They cannot read the workspace, capture new traces,
        change budgets, train or deploy. Network access is configured
        separately.
    </p>
</div>
