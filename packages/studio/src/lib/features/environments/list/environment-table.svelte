<!--
    @component
    Saved workflow environments the page already filtered: tools, train/dev/test counts
    and data origin. A name opens the environment. Compare stays disabled while the
    source permission blocks new use, but the row stays visible and opens.
-->
<script lang="ts">
    import FlaskIcon from "@lucide/svelte/icons/flask-conical";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import {
        sourceBlockedReason,
        sourceUseBlocked,
    } from "#lib/features/environments/source-permission.ts";
    import { short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { compareEnvironment, openEnvironment } from "../open.ts";
    import { tryExampleEnvironment } from "./actions.ts";
    import {
        environmentTools,
        splitCounts,
        type WorkflowEnvironmentSummary,
    } from "./list.ts";

    interface Props {
        items: readonly WorkflowEnvironmentSummary[];
        /** How many environments are loaded before filtering. */
        total: number;
    }

    let { items, total }: Props = $props();

    const studio = useStudio();
</script>

{#if items.length}
    <Table.Root data-stacked>
        <Table.Header>
            <Table.Row>
                <Table.Head>Environment</Table.Head>
                <Table.Head>Tools</Table.Head>
                <Table.Head>Train / dev / test</Table.Head>
                <Table.Head>Data</Table.Head>
                <Table.Head><span class="sr-only">Actions</span></Table.Head>
            </Table.Row>
        </Table.Header>
        <Table.Body>
            {#each items as environment (environment.id)}
                {@const tools = environmentTools(environment)}
                {@const blocked = sourceUseBlocked(
                    environment.source_eligibility,
                )}
                <Table.Row>
                    <Table.Cell data-wide>
                        <div class="flex flex-col items-start">
                            <Button
                                variant="link"
                                class="h-auto p-0 whitespace-normal"
                                onclick={() =>
                                    openEnvironment(studio, {
                                        id: environment.id,
                                        name: environment.name,
                                    })}
                            >
                                {environment.name ?? short(environment.id)}
                            </Button>
                            <small
                                class="font-mono text-xs text-muted-foreground"
                            >
                                {short(environment.id)}
                            </small>
                        </div>
                    </Table.Cell>
                    <Table.Cell data-label="Tools">
                        <div class="flex flex-col">
                            <span>{tools.label}</span>
                            {#if tools.more}
                                <small class="text-xs text-muted-foreground">
                                    +{tools.more} more
                                </small>
                            {/if}
                        </div>
                    </Table.Cell>
                    <Table.Cell
                        data-label="Train / dev / test"
                        class="tabular-nums"
                    >
                        {splitCounts(environment)}
                    </Table.Cell>
                    <Table.Cell data-label="Data">
                        <div class="flex flex-wrap items-center gap-1">
                            <StatusBadge status={environment.evidence_kind} />
                            {#if blocked}
                                <Badge variant="warning">Source blocked</Badge>
                            {/if}
                        </div>
                    </Table.Cell>
                    <Table.Cell data-wide class="text-right">
                        <ActionButton
                            variant="ghost"
                            size="sm"
                            disabled={blocked}
                            title={blocked ? sourceBlockedReason : undefined}
                            aria-label="Compare {environment.name ?? ''}"
                            action={() =>
                                compareEnvironment(studio, environment.id, {})}
                        >
                            Compare
                        </ActionButton>
                    </Table.Cell>
                </Table.Row>
            {/each}
        </Table.Body>
    </Table.Root>
{:else if total}
    <EmptyState
        icon={FlaskIcon}
        title="No matching environments"
        description="Try a different filter."
    />
{:else}
    <EmptyState
        artwork="environment"
        title="No environments yet"
        description="Start with reviewed traces or a sample workflow."
    >
        {#snippet action()}
            <ActionButton
                variant="outline"
                action={() => tryExampleEnvironment(studio)}
            >
                Try an example
            </ActionButton>
        {/snippet}
    </EmptyState>
{/if}
