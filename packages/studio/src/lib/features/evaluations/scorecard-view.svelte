<!--
    @component
    A saved quality and cost scorecard: the recommendation, and each model's pass rate,
    interval, latency and estimated cost per success. No production setting changes.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { labelStatus } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { scorecardRow } from "./logic.ts";
    import type { Scorecard } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let scorecard = $state<Scorecard | null>(null);
    let failure = $state("");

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
            const loaded = await studio.api<Scorecard>(
                `/v1/decisions/scorecards/${encodeURIComponent(id)}`,
            );
            if (!current()) return;
            scorecard = loaded;
            failure = "";
            studio.selected = { type: "scorecard", id };
            studio.retitleDetail(
                detail.key,
                String(loaded.content?.name || "Scorecard"),
                "Quality & cost",
            );
        } catch (error) {
            if (current())
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }
</script>

{#if failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This scorecard could not be loaded.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else if !scorecard}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-12 w-full" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const c = scorecard.content ?? {}}
    <div class="flex flex-col gap-4">
        <div class="flex flex-col gap-1 rounded-lg border p-3">
            <strong class="text-sm font-medium">
                {labelStatus(c.recommendation?.action)}
            </strong>
            <p class="text-sm text-muted-foreground">
                {(c.recommendation?.reasons ?? []).map(labelStatus).join(" · ")}
            </p>
        </div>
        <p class="text-sm">
            {`${Number(c.monthly_tasks ?? 0).toLocaleString()} tasks / month · Prices dated ${c.price_date ?? "—"}`}
        </p>
        <Table.Root data-stacked>
            <Table.Header>
                <Table.Row>
                    <Table.Head>Model</Table.Head>
                    <Table.Head>Pass rate</Table.Head>
                    <Table.Head>95% interval</Table.Head>
                    <Table.Head>p95</Table.Head>
                    <Table.Head>Cost / success</Table.Head>
                    <Table.Head>Criteria</Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each c.rows ?? [] as source, index (index)}
                    {@const row = scorecardRow(source)}
                    <Table.Row>
                        <Table.Cell data-wide>
                            <div class="flex flex-col">
                                <span>{row.target}</span>
                                <small class="text-xs text-muted-foreground">
                                    {row.arm}
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell data-label="Pass rate">
                            {row.score}
                        </Table.Cell>
                        <Table.Cell data-label="95% interval">
                            {row.interval}
                        </Table.Cell>
                        <Table.Cell data-label="p95">{row.p95}</Table.Cell>
                        <Table.Cell data-label="Cost / success">
                            {row.cost}
                        </Table.Cell>
                        <Table.Cell data-label="Criteria">
                            <StatusBadge
                                status={row.passed ? "passed" : "blocked"}
                            />
                        </Table.Cell>
                    </Table.Row>
                {/each}
            </Table.Body>
        </Table.Root>
        <p class="text-sm text-muted-foreground">
            Cost is an estimate using your inputs. No production setting
            changed.
        </p>
        <RawDetails
            value={c}
            title="Cost breakdowns, reasons and assumptions"
        />
    </div>
{/if}
