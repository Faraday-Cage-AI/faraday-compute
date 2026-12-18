<!--
    @component
    Workflow comparison runs the page already filtered, with the environment, state,
    models and responses received. A run opens its report. Partial and interrupted runs
    show their own state; nothing here marks a run as passed.
-->
<script lang="ts">
    import type { Snippet } from "svelte";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import ChartIcon from "@lucide/svelte/icons/chart-column";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { date, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { EnvironmentReport, Environments } from "../types.ts";
    import { openEnvironmentReport, startModelComparison } from "../open.ts";
    import { comparisonRow } from "./list.ts";

    interface Props {
        prepareData?: Snippet;
        reports: readonly EnvironmentReport[];
        /** How many comparison runs are loaded before filtering. */
        total: number;
        /** Loaded environments, for the environment names. */
        environments: Environments;
    }

    let { reports, total, environments, prepareData }: Props = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
</script>

{#if reports.length}
    <Table.Root data-stacked>
        <Table.Header>
            <Table.Row>
                <Table.Head>Environment</Table.Head>
                <Table.Head>Status</Table.Head>
                <Table.Head>Models</Table.Head>
                <Table.Head>Responses</Table.Head>
                <Table.Head>Created</Table.Head>
            </Table.Row>
        </Table.Header>
        <Table.Body>
            {#each reports as report, index (report.id ?? index)}
                {@const row = comparisonRow(report, environments)}
                <Table.Row>
                    <Table.Cell data-wide>
                        <div class="flex flex-col items-start">
                            <Button
                                variant="link"
                                class="h-auto p-0 whitespace-normal"
                                onclick={() =>
                                    openEnvironmentReport(
                                        studio,
                                        String(report.id ?? ""),
                                    )}
                            >
                                {row.name}
                            </Button>
                            <small class="text-xs text-muted-foreground">
                                {row.split} · {short(report.id)}
                            </small>
                        </div>
                    </Table.Cell>
                    <Table.Cell data-label="Status">
                        <div class="flex flex-wrap items-center gap-1">
                            <StatusBadge status={row.state} />
                            <StatusBadge status={row.evidence} />
                        </div>
                    </Table.Cell>
                    <Table.Cell data-label="Models" class="whitespace-normal">
                        {#each (report.plan?.spec?.models as string[]) ?? [] as model, index (index)}
                            <span class="block wrap-anywhere" title={model}>
                                {modelLabel(model)}
                            </span>
                        {/each}
                    </Table.Cell>
                    <Table.Cell data-label="Responses" class="tabular-nums">
                        {row.responses}
                    </Table.Cell>
                    <Table.Cell
                        data-label="Created"
                        class="text-muted-foreground"
                    >
                        {date(report.created_at as string | undefined)}
                    </Table.Cell>
                </Table.Row>
            {/each}
        </Table.Body>
    </Table.Root>
{:else if total}
    <EmptyState
        icon={ChartIcon}
        title="No matching comparisons"
        description="Try a different filter."
    />
{:else}
    <EmptyState
        artwork="evaluation"
        title="No comparisons yet"
        description={prepareData
            ? "Start a comparison with a saved task set, or prepare new data."
            : "Compare models on the same tasks."}
    >
        {#snippet action()}
            {#if prepareData}
                <div class="flex flex-wrap justify-center gap-2">
                    {@render prepareData()}
                </div>
            {:else}
                <ActionButton action={() => startModelComparison(studio)}>
                    Benchmark models
                </ActionButton>
            {/if}
        {/snippet}
    </EmptyState>
{/if}
