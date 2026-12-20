<!--
    @component
    The same run list on Overview and Training. Filtering doesn't change a run's label.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import {
        managedMethodLabel,
        managedRunTitle,
    } from "#lib/features/training/managed.ts";
    import ManagedStatusBadge from "#lib/features/training/managed-status-badge.svelte";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import type { ManagedRun } from "#lib/features/training/types.ts";
    import {
        creationTime,
        distinguish,
    } from "#lib/features/models/identity.ts";
    import { useStudio } from "#lib/state/context.ts";

    interface Props {
        runs: ManagedRun[];
    }

    let { runs }: Props = $props();

    const studio = useStudio();
    const qualifiers = $derived(
        distinguish(studio.managed.items, managedRunTitle),
    );
</script>

<Table.Root data-stacked>
    <Table.Header>
        <Table.Row>
            <Table.Head>Run</Table.Head>
            <Table.Head>Status</Table.Head>
            <Table.Head>Base model</Table.Head>
            <Table.Head>Evaluation</Table.Head>
            <Table.Head>Created</Table.Head>
        </Table.Row>
    </Table.Header>
    <Table.Body>
        {#each runs as run (run.id)}
            {@const evaluation = run.progress?.evaluation}
            <Table.Row>
                <Table.Cell data-wide>
                    <div class="flex flex-col items-start">
                        <Button
                            variant="link"
                            class="h-auto max-w-full p-0 text-left [overflow-wrap:anywhere] whitespace-normal"
                            onclick={() => openManagedRun(studio, run)}
                        >
                            {managedRunTitle(run)}
                            {#if qualifiers.has(run.id)}
                                <span class="sr-only">
                                    {qualifiers.get(run.id)}
                                </span>
                            {/if}
                        </Button>
                    </div>
                </Table.Cell>
                <Table.Cell data-label="Status">
                    <ManagedStatusBadge {run} />
                </Table.Cell>
                <Table.Cell data-label="Base model" data-wide>
                    <div class="flex flex-col">
                        <span class="[overflow-wrap:anywhere]">
                            {run.request?.model ?? ""}
                        </span>
                        <small class="text-xs text-muted-foreground">
                            {managedMethodLabel(run)}
                        </small>
                    </div>
                </Table.Cell>
                <Table.Cell data-label="Evaluation">
                    {evaluation
                        ? `${evaluation.passed} / ${evaluation.total} passed`
                        : "—"}
                </Table.Cell>
                <Table.Cell data-label="Created">
                    {qualifiers.get(run.id) ||
                        creationTime(run.created_at) ||
                        "—"}
                </Table.Cell>
            </Table.Row>
        {/each}
    </Table.Body>
</Table.Root>
