<!--
    @component
    A load test's measured and warmup batches, with the reviewed plan and request
    journal. An unfinished run stays inspectable; its results are never release evidence.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { batchRow, originLabel } from "./logic.ts";
    import type { LoadBatch, LoadTestResult } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let result = $state<LoadTestResult | null>(null);
    let failure = $state("");

    const batches = $derived(result?.batches ?? []);
    const measuredBatches = $derived(
        batches.filter((b) => b.phase === "measured"),
    );
    const warmupBatches = $derived(batches.filter((b) => b.phase === "warmup"));

    onMount(() => {
        void load();
    });

    async function load() {
        const generation = studio.viewGeneration;
        const current = () =>
            studio.epoch === epoch &&
            studio.viewGeneration === generation &&
            studio.detail?.key === detail.key;
        try {
            const loaded = await studio.api<LoadTestResult>(
                `/v1/learning/load-tests/${encodeURIComponent(id)}`,
            );
            if (!current()) return;
            result = loaded;
            failure = "";
            studio.selected = { type: "load-test", id };
        } catch (error) {
            if (!current()) return;
            failure = error instanceof Error ? error.message : String(error);
            if (result) throw error;
        }
    }
</script>

{#snippet batchTable(items: LoadBatch[])}
    {#if items.length}
        <Table.Root data-stacked>
            <Table.Header>
                <Table.Row>
                    <Table.Head>Model / arm</Table.Head>
                    <Table.Head>Round</Table.Head>
                    <Table.Head>Requests</Table.Head>
                    <Table.Head>Passed / errors</Table.Head>
                    <Table.Head>p95 ms</Table.Head>
                    <Table.Head>Completed / sec</Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each items as batch, index (index)}
                    {@const row = batchRow(batch)}
                    <Table.Row>
                        <Table.Cell data-wide>
                            <div class="flex flex-col">
                                <span>{row.target}</span>
                                <small class="text-xs text-muted-foreground">
                                    {row.arm}
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell data-label="Round">
                            {row.repetition}
                        </Table.Cell>
                        <Table.Cell data-label="Requests">
                            {row.requests}
                        </Table.Cell>
                        <Table.Cell data-label="Passed / errors">
                            {row.outcomes}
                        </Table.Cell>
                        <Table.Cell data-label="p95 ms">{row.p95}</Table.Cell>
                        <Table.Cell data-label="Completed / sec">
                            {row.throughput}
                        </Table.Cell>
                    </Table.Row>
                {/each}
            </Table.Body>
        </Table.Root>
    {:else}
        <p class="text-sm text-muted-foreground">
            No finalized batches yet. The request journal below includes
            recorded partial work.
        </p>
    {/if}
{/snippet}

{#if !result && failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This load test could not be loaded.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else if !result}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-5 w-40" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const r = result}
    {@const summary = r.summary ?? {}}
    {@const tokens = summary.reported_tokens ?? {}}
    <div class="flex flex-col gap-4">
        <div class="flex flex-wrap gap-2">
            <StatusBadge status={r.status} />
            <StatusBadge
                status={originLabel(r.transport, r.plan?.evidence_kind)}
            />
        </div>
        <KeyValues
            entries={[
                ["Concurrency", r.plan?.load?.concurrency],
                ["Repetitions", r.plan?.load?.repetitions],
                ["Planned requests", r.plan?.requests_planned],
                ["Completed attempts", summary.completed],
                ["Unfinished outcomes", summary.pending],
                ["Distinct measured cases", r.measured?.unique_cases],
                [
                    "Reported tokens, including warmup",
                    summary.usage_complete
                        ? `${tokens.prompt ?? 0} input / ${tokens.completion ?? 0} output`
                        : "Incomplete / unknown total",
                ],
            ]}
        />
        {#if r.status === "incomplete"}
            <Alert.Root>
                <TriangleAlertIcon />
                <Alert.Title>
                    This run has not been finalized. Check the CLI or refresh to
                    see new results. Unfinished requests may still have incurred
                    charges.
                </Alert.Title>
            </Alert.Root>
        {/if}
        <section class="flex flex-col gap-2">
            <h3 class="text-sm font-medium">Measured batches</h3>
            {@render batchTable(measuredBatches)}
        </section>
        <Collapsible.Root>
            <Collapsible.Trigger
                class={cn(
                    buttonVariants({ variant: "ghost", size: "sm" }),
                    "group/warmup -ml-2.5",
                )}
            >
                <ChevronRightIcon
                    data-icon="inline-start"
                    class="transition-transform group-data-[state=open]/warmup:rotate-90"
                />
                Warmup batches
            </Collapsible.Trigger>
            <Collapsible.Content class="pt-2">
                {@render batchTable(warmupBatches)}
            </Collapsible.Content>
        </Collapsible.Root>
        <p class="text-xs text-muted-foreground">
            Latency covers the client request and grading. Throughput includes
            scheduling and local journaling overhead; it is not a production
            capacity claim. Repeated cases are not independent quality samples.
            Use a separate quality comparison before release.
        </p>
        <div class="flex flex-wrap gap-2">
            <ActionButton variant="outline" action={load}>
                Refresh results
            </ActionButton>
            <Button
                variant="outline"
                onclick={() => studio.saveJson(r, `${id}.json`)}
            >
                Download results
            </Button>
        </div>
        <RawDetails value={r} title="Request journal and reviewed plan" />
    </div>
{/if}
