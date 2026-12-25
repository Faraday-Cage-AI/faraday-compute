<!--
    @component
    "Training metrics" of a run: the selected metric's latest value, its chart and its
    recorded values, read from the saved run journal. A failed or unavailable read keeps
    the last observations with a notice. The selection survives refreshes.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import {
        NativeSelect,
        NativeSelectOption,
    } from "#lib/components/ui/native-select/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import MetricsChart from "./metrics-chart.svelte";
    import {
        downloadManagedMetrics,
        managedMetricsWarning,
        metricNumber,
        trainingMetricChart,
        trainingMetricKeys,
        trainingMetricLabels,
        trainingMetricPoints,
        type ManagedMetricsView,
    } from "./metrics.ts";

    interface Props {
        view: ManagedMetricsView;
        retry: () => void;
    }

    let { view, retry }: Props = $props();

    const studio = useStudio();
    const id = $props.id();
    let width = $state(640);

    const snapshot = $derived(view.data?.snapshot ?? null);
    const keys = $derived(trainingMetricKeys(snapshot));
    const metric = $derived(
        keys.includes(view.metric) ? view.metric : (keys[0] ?? "loss"),
    );
    const points = $derived(trainingMetricPoints(snapshot, metric));
    const chart = $derived(
        trainingMetricChart(points, metric, width < 480 ? 360 : 640),
    );
    const warning = $derived(managedMetricsWarning(view));
</script>

<section aria-labelledby="{id}-title" class="flex flex-col gap-3">
    <div class="flex flex-wrap items-center gap-2">
        <h3 id="{id}-title" class="mr-auto text-sm font-medium">
            Training metrics
        </h3>
        <label class="sr-only" for="{id}-metric">Training metric</label>
        <NativeSelect
            id="{id}-metric"
            size="sm"
            disabled={!keys.length}
            value={metric}
            onchange={(event) =>
                (view.metric = (
                    event.currentTarget as HTMLSelectElement
                ).value)}
        >
            {#each keys as key (key)}
                <NativeSelectOption value={key}>
                    {trainingMetricLabels[key]}
                </NativeSelectOption>
            {/each}
        </NativeSelect>
        <Button
            variant="ghost"
            size="sm"
            disabled={!snapshot}
            onclick={() => downloadManagedMetrics(studio, view)}
        >
            Download metrics
        </Button>
    </div>
    <div class="flex flex-col gap-2 text-sm" bind:clientWidth={width}>
        {#if warning}
            <p role="status" class="text-muted-foreground">{warning}</p>
        {/if}
        {#if view.paused}
            <Button
                size="sm"
                variant="outline"
                class="self-start"
                disabled={view.pending}
                onclick={retry}
            >
                Refresh metrics
            </Button>
        {/if}
        {#if !view.data && !view.error}
            <p role="status" class="text-muted-foreground">
                Loading observations…
            </p>
        {:else if !snapshot && !view.error}
            <p class="text-muted-foreground">
                No optimizer observations have been reported.
            </p>
        {:else if snapshot}
            <div class="flex flex-wrap items-baseline gap-2">
                <strong>Step {snapshot.steps} / {snapshot.max_steps}</strong>
                <span class="text-xs text-muted-foreground">
                    Last reported {timestamp(snapshot.observed_at)}
                </span>
            </div>
            {#if chart}
                <p class="text-2xl font-semibold tabular-nums">
                    {metricNumber(points.at(-1)?.values[metric])}
                </p>
                <MetricsChart {chart} />
                <Collapsible.Root>
                    <Collapsible.Trigger
                        class={cn(
                            buttonVariants({ variant: "ghost", size: "sm" }),
                            "group/values -ml-2.5",
                        )}
                    >
                        <ChevronRightIcon
                            data-icon="inline-start"
                            class="transition-transform group-data-[state=open]/values:rotate-90"
                        />
                        Recorded values
                    </Collapsible.Trigger>
                    <Collapsible.Content>
                        <Table.Root>
                            <Table.Header>
                                <Table.Row>
                                    <Table.Head>Step</Table.Head>
                                    <Table.Head>
                                        {trainingMetricLabels[metric]}
                                    </Table.Head>
                                    <Table.Head>Elapsed</Table.Head>
                                </Table.Row>
                            </Table.Header>
                            <Table.Body>
                                {#each points as point (point.step)}
                                    <Table.Row>
                                        <Table.Cell>{point.step}</Table.Cell>
                                        <Table.Cell>
                                            {metricNumber(point.values[metric])}
                                        </Table.Cell>
                                        <Table.Cell>
                                            {metricNumber(
                                                point.elapsed_seconds,
                                            )} s
                                        </Table.Cell>
                                    </Table.Row>
                                {/each}
                            </Table.Body>
                        </Table.Root>
                    </Collapsible.Content>
                </Collapsible.Root>
            {:else}
                <p class="text-muted-foreground">
                    Waiting for a numeric logging interval.
                </p>
            {/if}
            {#if snapshot.omitted_values}
                <p class="text-muted-foreground">
                    {snapshot.omitted_values} invalid metric values were omitted.
                </p>
            {/if}
        {/if}
    </div>
    <Collapsible.Root>
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/help -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/help:rotate-90"
            />
            About these metrics
        </Collapsible.Trigger>
        <Collapsible.Content>
            <p class="text-sm text-muted-foreground">
                Values come from completed optimizer logging intervals. Loss
                covers the reported training batches; model quality is measured
                in the held-out evaluation. Up to 200 intervals are retained.
                Last reported steps do not establish exported weights or a
                finished run.
            </p>
        </Collapsible.Content>
    </Collapsible.Root>
</section>
