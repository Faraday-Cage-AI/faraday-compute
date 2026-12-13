<!--
    @component
    Recorded endpoint load tests, with their state and recorded/planned requests. A run
    opens its results; "Load test command" shows the CLI workflow.
-->
<script lang="ts">
    import GaugeIcon from "@lucide/svelte/icons/gauge";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import Panel from "#lib/components/studio/panel.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { date, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openLoadHelp } from "./load-help.ts";
    import { originLabel } from "./logic.ts";
    import { openLoadTest } from "./open.ts";

    const studio = useStudio();
    const tests = $derived(studio.loadTests);
</script>

{#snippet action()}
    <Button variant="outline" size="sm" onclick={() => openLoadHelp(studio)}>
        Load test command
    </Button>
{/snippet}

<Panel title="Load tests" level={3} count={tests.length} {action}>
    {#if tests.length}
        <Table.Root data-stacked>
            <Table.Header>
                <Table.Row>
                    <Table.Head>Run</Table.Head>
                    <Table.Head>State</Table.Head>
                    <Table.Head>Models / concurrency</Table.Head>
                    <Table.Head>Recorded / planned</Table.Head>
                    <Table.Head>
                        <span class="sr-only">Actions</span>
                    </Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each tests as test, index (test.id ?? index)}
                    {@const id = String(test.id ?? "")}
                    <Table.Row>
                        <Table.Cell data-wide>
                            <div class="flex flex-col items-start">
                                <Button
                                    variant="link"
                                    class="h-auto p-0 font-mono"
                                    onclick={() => openLoadTest(studio, id)}
                                >
                                    {short(id)}
                                </Button>
                                <small class="text-xs text-muted-foreground">
                                    {date(test.created_at)} · {originLabel(
                                        test.transport,
                                        test.evidence_kind,
                                    )}
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell data-label="State">
                            <StatusBadge status={test.status} />
                        </Table.Cell>
                        <Table.Cell data-label="Models / concurrency">
                            {test.targets ?? 0} / {test.concurrency ?? 0}
                        </Table.Cell>
                        <Table.Cell data-label="Recorded / planned">
                            {test.settled ?? 0} / {test.planned ?? 0}
                        </Table.Cell>
                        <Table.Cell data-wide class="text-right">
                            <Button
                                variant="ghost"
                                size="sm"
                                aria-label="View results {short(id)}"
                                onclick={() => openLoadTest(studio, id)}
                            >
                                View results
                            </Button>
                        </Table.Cell>
                    </Table.Row>
                {/each}
            </Table.Body>
        </Table.Root>
    {:else}
        <EmptyState
            icon={GaugeIcon}
            title="No load tests yet"
            description="Measure endpoint latency and throughput with a bounded number of concurrent requests. Start with a preview."
        >
            {#snippet action()}
                <Button variant="outline" onclick={() => openLoadHelp(studio)}>
                    Set up a load test
                </Button>
            {/snippet}
        </EmptyState>
    {/if}
</Panel>
