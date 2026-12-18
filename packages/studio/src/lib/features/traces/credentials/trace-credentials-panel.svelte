<!--
    @component
    The application credentials of this workspace, with the button that connects another
    application. Reads `studio.traceCredentials`.
-->
<script lang="ts">
    import PlusIcon from "@lucide/svelte/icons/plus";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import Panel from "#lib/components/studio/panel.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { date } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { TraceCredential } from "../types.ts";
    import { contentLabel } from "./logic.ts";
    import { newTraceCredential, openTraceCredential } from "./open.ts";

    const studio = useStudio();

    const credentials = $derived(
        studio.traceCredentials.items as TraceCredential[],
    );
</script>

<Panel title="Application access" count={credentials.length}>
    {#snippet action()}
        <Button variant="outline" onclick={() => newTraceCredential(studio)}>
            <PlusIcon data-icon="inline-start" />
            Add application
        </Button>
    {/snippet}
    <div class="flex flex-col gap-3">
        <p class="text-sm text-muted-foreground">
            Give each service its own expiring credential. It can submit traces
            and permitted outcomes for one workflow; it cannot read, review,
            train or deploy.
        </p>
        {#if studio.traceCredentials.errors.length}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Title>
                    A credential policy failed integrity checks. The operator
                    must inspect and revoke the affected credential.
                </Alert.Title>
            </Alert.Root>
        {/if}
        {#if credentials.length}
            <Table.Root data-stacked>
                <Table.Header>
                    <Table.Row>
                        <Table.Head>Application</Table.Head>
                        <Table.Head>Access</Table.Head>
                        <Table.Head>Captured records</Table.Head>
                        <Table.Head>Expires</Table.Head>
                        <Table.Head>
                            <span class="sr-only">Actions</span>
                        </Table.Head>
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {#each credentials as credential, index (credential.id ?? index)}
                        <Table.Row>
                            <Table.Cell data-wide>
                                <div class="flex flex-col items-start">
                                    <Button
                                        variant="link"
                                        class="h-auto p-0"
                                        onclick={() =>
                                            openTraceCredential(
                                                studio,
                                                credential,
                                            )}
                                    >
                                        {credential.name}
                                    </Button>
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {credential.capture.project} / {credential
                                            .capture.workflow}
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell data-label="Access">
                                <div class="flex flex-col items-start gap-1">
                                    <StatusBadge status={credential.status} />
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {contentLabel(credential.capture)}
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell data-label="Captured records">
                                <div class="flex flex-col">
                                    <span>
                                        {credential.used} / {credential.max_records}
                                    </span>
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {credential.records_per_minute} per minute
                                    </small>
                                </div>
                            </Table.Cell>
                            <Table.Cell data-label="Expires">
                                {date(credential.expires_at)}
                            </Table.Cell>
                            <Table.Cell class="text-right">
                                <Button
                                    variant="ghost"
                                    size="sm"
                                    aria-label="Manage {credential.name}"
                                    onclick={() =>
                                        openTraceCredential(studio, credential)}
                                >
                                    Manage
                                </Button>
                            </Table.Cell>
                        </Table.Row>
                    {/each}
                </Table.Body>
            </Table.Root>
        {:else}
            <EmptyState
                title="No application credentials yet"
                description="Start with metadata and add content only after a data review."
            />
        {/if}
    </div>
</Panel>
