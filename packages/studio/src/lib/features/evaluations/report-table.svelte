<!--
    @component
    Saved paired comparison reports: when each was created, how many models it compared,
    where its cases came from and whether its gate passed. A row opens the report detail.
-->
<script lang="ts">
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { openCompareHelp } from "#lib/features/reviews/open.ts";
    import { date, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openReport } from "./open-report.ts";
    import type { EvaluationReport } from "./types.ts";

    interface Props {
        reports: readonly EvaluationReport[];
        /** The lesson set the comparison command is for, when the table shows one. */
        capability?: string;
    }

    let { reports, capability }: Props = $props();

    const studio = useStudio();

    const origin = (report: EvaluationReport) =>
        report.transport === "fixture" ? "Simulated" : report.transport;
</script>

{#if reports.length}
    <Table.Root data-stacked>
        <Table.Header>
            <Table.Row>
                <Table.Head>Report</Table.Head>
                <Table.Head>Models</Table.Head>
                <Table.Head>Origin</Table.Head>
                <Table.Head>Gate</Table.Head>
                <Table.Head><span class="sr-only">Actions</span></Table.Head>
            </Table.Row>
        </Table.Header>
        <Table.Body>
            {#each reports as report, index (report.id ?? index)}
                <Table.Row>
                    <Table.Cell data-wide>
                        <div class="flex flex-col items-start">
                            <Button
                                variant="link"
                                class="h-auto p-0 font-mono"
                                onclick={() => openReport(studio, report)}
                            >
                                {short(report.id)}
                            </Button>
                            <small class="text-xs text-muted-foreground">
                                {date(report.created_at)}
                            </small>
                        </div>
                    </Table.Cell>
                    <Table.Cell data-label="Models">
                        {Object.keys(report.targets ?? {}).length}
                    </Table.Cell>
                    <Table.Cell data-label="Origin">
                        <div class="flex items-center gap-2">
                            <StatusBadge status={report.evidence_kind} />
                            <small class="text-xs text-muted-foreground">
                                {origin(report)}
                            </small>
                        </div>
                    </Table.Cell>
                    <Table.Cell data-label="Gate">
                        <StatusBadge
                            status={report.gate_passed ? "passed" : "blocked"}
                        />
                    </Table.Cell>
                    <Table.Cell class="text-right">
                        <Button
                            variant="ghost"
                            size="sm"
                            aria-label="View report {short(report.id)}"
                            onclick={() => openReport(studio, report)}
                        >
                            View report
                        </Button>
                    </Table.Cell>
                </Table.Row>
            {/each}
        </Table.Body>
    </Table.Root>
{:else}
    <EmptyState
        title="No comparison reports"
        description="Run a paired comparison with the CLI. Saved reports are available here for review."
    >
        {#snippet action()}
            <Button
                variant="outline"
                onclick={() => openCompareHelp(studio, capability)}
            >
                Comparison command
            </Button>
        {/snippet}
    </EmptyState>
{/if}
