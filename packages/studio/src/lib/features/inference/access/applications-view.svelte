<!--
    @component
    Who may call models: application credentials and teammate chat access, with their
    allowances and expiry.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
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
    const modelLabel = $derived(modelLabels(studio));
    const epoch = studio.epoch;

    let records = $state<InferenceGrants | null>(null);
    let error = $state("");
    let showInactive = $state(false);
    const inactive = (grant: InferenceGrants["items"][number]) =>
        grant.status === "revoked" || grant.status === "expired";
    const items = $derived(records?.items ?? []);
    const currentGrants = $derived(items.filter((grant) => !inactive(grant)));
    const archived = $derived(items.filter(inactive));
    const visible = $derived(showInactive ? archived : currentGrants);
    const pageSize = 8;
    let page = $state(0);
    const last = $derived(
        Math.max(0, Math.ceil(visible.length / pageSize) - 1),
    );
    const offset = $derived(Math.min(page, last) * pageSize);

    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    async function load() {
        const loaded = await studio.api<InferenceGrants>(
            "/v1/inference/credentials",
        );
        if (!current()) return;
        records = loaded;
        if (!loaded.items.some(inactive)) showInactive = false;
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
            {#if archived.length}
                <div
                    class="flex flex-wrap gap-1"
                    role="group"
                    aria-label="Access status"
                >
                    {#each [false, true] as history (history)}
                        <Button
                            size="sm"
                            aria-pressed={showInactive === history}
                            variant={showInactive === history
                                ? "secondary"
                                : "ghost"}
                            onclick={() => {
                                showInactive = history;
                                page = 0;
                            }}
                        >
                            {history ? "Expired & revoked" : "Current"} · {history
                                ? archived.length
                                : currentGrants.length}
                        </Button>
                    {/each}
                </div>
            {/if}
            {#if visible.length}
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
                        {#each visible.slice(offset, offset + pageSize) as record (record.id)}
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
                                            {record.member_email ||
                                                record.project}
                                        </small>
                                    </div>
                                </Table.Cell>
                                <Table.Cell data-label="Models">
                                    <div
                                        class="flex flex-col items-start gap-1"
                                    >
                                        <StatusBadge status={record.status} />
                                        <small
                                            class="text-xs text-muted-foreground"
                                        >
                                            {modelLabel(
                                                record.models[0]?.endpoint,
                                            )}
                                            {#if record.models.length > 1}
                                                +{record.models.length - 1} more{/if}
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
                {#if last > 0}
                    <div
                        class="flex items-center justify-end gap-2 text-xs text-muted-foreground"
                    >
                        {offset + 1}–{Math.min(
                            offset + pageSize,
                            visible.length,
                        )} of {visible.length}
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={!offset}
                            onclick={() => (page = Math.min(page, last) - 1)}
                        >
                            Previous
                        </Button>
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={page >= last}
                            onclick={() => page++}
                        >
                            Next
                        </Button>
                    </div>
                {/if}
            {:else}
                <EmptyState
                    title="No current access"
                    description="Add a teammate or connect an application."
                />
            {/if}
        {:else}
            <EmptyState
                title="No access granted"
                description="Choose who can use a model and set a limit."
            />
        {/if}
    {/if}
    <p class="text-xs text-muted-foreground">
        Credentials allow inference and request status only. Configure network
        access separately.
    </p>
</div>
