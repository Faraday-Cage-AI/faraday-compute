<!--
    @component
    A report's "Compare results" table: per-model pass counts, rollout timing, token
    estimates and recorded cost per passing task, with what the numbers include. Older
    reports without metrics show the pass summary instead.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { openPairedResults } from "../open.ts";
    import { comparisonMeasurements } from "./measurements.ts";
    import type { ComparisonReport } from "./types.ts";

    let { report }: { report: ComparisonReport } = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const measured = $derived(comparisonMeasurements(report));
</script>

{#if measured.kind === "summary"}
    <Table.Root aria-label="Results" data-stacked>
        <Table.Header>
            <Table.Row>
                <Table.Head>Endpoint</Table.Head>
                <Table.Head>Passed</Table.Head>
                <Table.Head>Coverage gaps</Table.Head>
                <Table.Head>Finished / planned</Table.Head>
            </Table.Row>
        </Table.Header>
        <Table.Body>
            {#each measured.rows as row, index (index)}
                <Table.Row>
                    <Table.Cell data-label="Endpoint" title={row.model}>
                        {modelLabel(row.model)}
                    </Table.Cell>
                    <Table.Cell data-label="Passed">{row.passed}</Table.Cell>
                    <Table.Cell data-label="Coverage gaps">
                        {row.coverage_gaps}
                    </Table.Cell>
                    <Table.Cell data-label="Finished / planned">
                        {row.completed_cases} / {row.planned_cases}
                    </Table.Cell>
                </Table.Row>
            {/each}
        </Table.Body>
    </Table.Root>
{:else}
    <section aria-label="Compare results" class="flex flex-col gap-2 text-sm">
        <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="font-medium">Compare results</h3>
            {#if measured.paired && report.id}
                {@const id = report.id}
                <Button
                    variant="link"
                    size="sm"
                    class="h-auto px-0"
                    onclick={() => openPairedResults(studio, id)}
                >
                    Compare with baseline
                </Button>
            {/if}
        </div>
        {#if measured.loadNote}
            <p class="text-xs text-muted-foreground">{measured.loadNote}</p>
        {/if}
        <Table.Root aria-label="Compare results" data-stacked>
            <Table.Header>
                <Table.Row>
                    <Table.Head>Model</Table.Head>
                    <Table.Head>
                        {measured.load ? "Trials" : "Tasks"} passed
                    </Table.Head>
                    <Table.Head>Rollout p50</Table.Head>
                    <Table.Head>Rollout p95</Table.Head>
                    {#if measured.load}
                        <Table.Head>Trials / s</Table.Head>
                    {/if}
                    <Table.Head>Token estimate / pass</Table.Head>
                    <Table.Head>Model cost / pass</Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each measured.rows as row, index (index)}
                    <Table.Row>
                        <Table.Cell data-wide>
                            <strong title={row.model} class="block">
                                {modelLabel(row.model)}
                            </strong>
                            <small class="text-xs text-muted-foreground">
                                {row.state}
                            </small>
                        </Table.Cell>
                        <Table.Cell
                            data-label="{measured.load
                                ? 'Trials'
                                : 'Tasks'} passed"
                        >
                            {row.passed}
                            {#if row.rate}
                                <small
                                    class="block text-xs text-muted-foreground"
                                >
                                    {row.rate}
                                </small>
                            {/if}
                            {#if row.gaps}
                                <small
                                    class="block text-xs text-muted-foreground"
                                >
                                    {row.gaps}
                                </small>
                            {/if}
                        </Table.Cell>
                        <Table.Cell data-label="Rollout p50">
                            {row.p50}
                        </Table.Cell>
                        <Table.Cell data-label="Rollout p95">
                            {row.p95}
                        </Table.Cell>
                        {#if measured.load}
                            <Table.Cell data-label="Trials / s">
                                {row.throughput}
                            </Table.Cell>
                        {/if}
                        <Table.Cell data-label="Token estimate / pass">
                            <strong class="block">{row.estimate}</strong>
                            <small class="text-xs text-muted-foreground">
                                Estimate, not a charge
                            </small>
                        </Table.Cell>
                        <Table.Cell data-label="Model cost / pass">
                            <strong class="block">{row.price}</strong>
                            <small class="text-xs text-muted-foreground">
                                {row.recorded}
                            </small>
                        </Table.Cell>
                    </Table.Row>
                {/each}
            </Table.Body>
        </Table.Root>
        <Collapsible.Root>
            <Collapsible.Trigger
                class={cn(
                    buttonVariants({ variant: "ghost", size: "sm" }),
                    "group/method -ml-2.5",
                )}
            >
                <ChevronRightIcon
                    data-icon="inline-start"
                    class="transition-transform group-data-[state=open]/method:rotate-90"
                />
                What these numbers include
            </Collapsible.Trigger>
            <Collapsible.Content
                class="flex flex-col gap-2 pt-2 text-muted-foreground"
            >
                <p>
                    Rollout time covers model calls and recorded tool results.
                    It excludes queueing, Harbor verification and live-system
                    work. Percentiles appear only when every planned measured
                    task has a finished timing.
                </p>
                {#if measured.load}
                    <p>
                        Each endpoint runs in separate batches at the selected
                        concurrency. Throughput includes batch setup and
                        verification time. Warm-up is excluded from quality,
                        latency and throughput; caches are not cleared or
                        independently verified. Repeated trials do not increase
                        the number of independent test examples.
                    </p>
                {/if}
                <p>
                    Token estimates use provider-reported usage and the reviewed
                    rates, including reasoning once. They include failed
                    attempts and warm-up, stay unknown when any usage or needed
                    cache detail is missing, and do not release budget holds.
                    They exclude other operating costs.
                </p>
                <p>
                    Model cost per pass includes recorded charges for failed
                    tasks too. Warm-up charges also count. It stays unavailable
                    until the run is complete and all request holds and outcomes
                    are resolved. Charges are operator-reviewed, not
                    provider-verified. Training, review, hosting, storage and
                    other operating costs are excluded.
                </p>
                <p>
                    These are observations from this run, not proof that a model
                    is faster, cheaper or ready for production.
                </p>
            </Collapsible.Content>
        </Collapsible.Root>
    </section>
{/if}
