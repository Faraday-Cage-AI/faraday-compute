<!--
    @component
    The latest managed runs on the Overview, without Training's filters. Each row opens
    its run.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { managedMethodLabel } from "#lib/features/training/managed.ts";
    import ManagedStatusBadge from "#lib/features/training/managed-status-badge.svelte";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import type { ManagedRun } from "#lib/features/training/types.ts";
    import { date, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";

    interface Props {
        runs: ManagedRun[];
    }

    let { runs }: Props = $props();

    const studio = useStudio();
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
                            class="h-auto p-0 whitespace-normal"
                            onclick={() => openManagedRun(studio, run)}
                        >
                            {run.request?.name ?? run.id}
                        </Button>
                        <small class="font-mono text-xs text-muted-foreground">
                            {short(run.id)}
                        </small>
                    </div>
                </Table.Cell>
                <Table.Cell data-label="Status">
                    <ManagedStatusBadge {run} />
                </Table.Cell>
                <Table.Cell data-label="Base model" data-wide>
                    <div class="flex flex-col">
                        <span class="break-all">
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
                    {date(run.created_at)}
                </Table.Cell>
            </Table.Row>
        {/each}
    </Table.Body>
</Table.Root>
