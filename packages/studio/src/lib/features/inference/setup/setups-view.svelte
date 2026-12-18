<!--
    @component
    The saved endpoint setups, newest first, with their approval status. A host operator
    approves the exact saved version before the destination is registered.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { date } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openSavedSetup, startInferenceSetup } from "./setup.ts";
    import type { SetupList } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;

    let records = $state<SetupList | null>(null);
    let failure = $state("");

    onMount(() => void load());

    async function load() {
        failure = "";
        try {
            const loaded = await studio.api<SetupList>("/v1/inference/setups");
            if (studio.epoch !== epoch || studio.detail?.key !== detail.key)
                return;
            records = loaded;
        } catch (error) {
            if (studio.epoch === epoch && studio.detail?.key === detail.key)
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }
</script>

<div class="flex flex-col gap-4">
    <p class="text-sm">
        Save your choices here. A host operator reviews the exact version before
        registering the destination.
    </p>
    <div class="flex flex-wrap gap-2">
        <ActionButton action={() => startInferenceSetup(studio)}>
            New setup
        </ActionButton>
        <ActionButton variant="outline" action={load}>
            Refresh setups
        </ActionButton>
    </div>
    {#if failure}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>Saved setups could not be loaded.</Alert.Title>
            <Alert.Description>{failure}</Alert.Description>
        </Alert.Root>
    {:else if !records}
        <div class="flex flex-col gap-2" aria-busy="true">
            <Skeleton class="h-24 w-full" />
        </div>
    {:else}
        {#if records.errors.length}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Description>
                    Some setups failed an integrity check. Ask the operator to
                    inspect the store.
                </Alert.Description>
            </Alert.Root>
        {/if}
        {#if records.items.length}
            <Table.Root data-stacked>
                <Table.Header>
                    <Table.Row>
                        <Table.Head>Model</Table.Head>
                        <Table.Head>Status</Table.Head>
                        <Table.Head>Saved</Table.Head>
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {#each records.items as record (record.id)}
                        <Table.Row>
                            <Table.Cell data-wide>
                                <div class="flex flex-col items-start gap-0.5">
                                    <ActionButton
                                        variant="link"
                                        class="h-auto p-0"
                                        action={() =>
                                            openSavedSetup(studio, record.id)}
                                    >
                                        {record.config.name}
                                    </ActionButton>
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {record.config.model ?? ""}
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell data-label="Status">
                                <div class="flex flex-col items-start gap-0.5">
                                    <StatusBadge
                                        status={record.status === "draft"
                                            ? "Awaiting host approval"
                                            : record.status}
                                    />
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        Version {record.revision}
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell data-label="Saved">
                                {date(record.updated_at)}
                            </Table.Cell>
                        </Table.Row>
                    {/each}
                </Table.Body>
            </Table.Root>
        {:else}
            <EmptyState
                title="Set up your first model"
                description="Choose a destination, data permissions and limits. Connect AWS and approve the setup when ready."
            />
        {/if}
    {/if}
    <p class="text-xs text-muted-foreground">
        Latest 200 setups. Credentials stay on the host. Saving sends no model
        request.
    </p>
</div>
