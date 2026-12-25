<!--
    @component
    Training's Recorded tab: imported cloud training receipts, with their read notices, a
    search bound to `studio.filter` and a refresh. Records are evidence only; none of them
    serves a model.
-->
<script lang="ts">
    import RefreshIcon from "@lucide/svelte/icons/refresh-cw";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import FilterInput from "#lib/components/studio/filter-input.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { date, filtered } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { managedMoney } from "./managed.ts";
    import { openTrainingRecord } from "./open.ts";
    import {
        belowBaseModel,
        refreshTrainingRecords,
        trainingRecordFilterText,
        trainingRecordItems,
    } from "./records.ts";

    const studio = useStudio();

    const records = $derived(studio.trainingRecords);
    const items = $derived(
        filtered(
            trainingRecordItems(records),
            trainingRecordFilterText,
            studio.filter,
        ),
    );
</script>

<div class="flex flex-col gap-3">
    {#if records.error}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>{records.error}</Alert.Title>
        </Alert.Root>
    {/if}
    {#if records.errors.length}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>
                {records.errors.length} recorded run(s) failed integrity checks.
            </Alert.Title>
        </Alert.Root>
    {/if}
    <p class="text-sm text-muted-foreground">
        Completed cloud jobs imported with their results. {records.next_cursor
            ? "Latest 100 shown. "
            : ""}Live endpoints are listed in Inference.
    </p>
    <div class="flex items-center gap-2">
        <div class="w-full sm:w-72">
            <FilterInput placeholder="Search recorded runs" />
        </div>
        <ActionButton
            variant="ghost"
            size="icon"
            aria-label="Refresh recorded training"
            title="Refresh recorded training"
            action={() => refreshTrainingRecords(studio)}
        >
            <RefreshIcon />
        </ActionButton>
    </div>
    {#if items.length}
        <Table.Root data-stacked>
            <Table.Header>
                <Table.Row>
                    <Table.Head>Run</Table.Head>
                    <Table.Head>Model</Table.Head>
                    <Table.Head>Baseline → trained</Table.Head>
                    <Table.Head>Training estimate</Table.Head>
                    <Table.Head>Inference</Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each items as record (record.id)}
                    {@const s = record.spec}
                    {@const e = s.evaluation}
                    <Table.Row>
                        <Table.Cell data-wide>
                            <div class="flex flex-col items-start">
                                <Button
                                    variant="link"
                                    class="h-auto px-0 whitespace-normal"
                                    onclick={() =>
                                        openTrainingRecord(studio, {
                                            id: record.id,
                                            name: s.name,
                                            model: s.model,
                                        })}
                                >
                                    {s.name}
                                </Button>
                                <small class="text-xs text-muted-foreground">
                                    {date(s.completed_at)} · Recorded
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell data-label="Model">
                            <div class="flex flex-col">
                                <span class="break-all">{s.model}</span>
                                <small class="text-xs text-muted-foreground">
                                    {String(s.adapter).toUpperCase()} · {String(
                                        s.method,
                                    ).toUpperCase()} · {s.optimizer_steps} steps
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell data-label="Baseline → trained">
                            <div class="flex flex-col">
                                <span>
                                    {e.baseline_passed}/{e.total} → {e.trained_passed}/{e.total}
                                </span>
                                <small class="text-xs text-muted-foreground">
                                    {belowBaseModel(s)
                                        ? "Below baseline"
                                        : "Recorded evaluation"}
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell data-label="Training estimate">
                            <div class="flex flex-col">
                                <span>
                                    {managedMoney(
                                        s.training_compute_estimate_usd,
                                    )}
                                </span>
                                <small class="text-xs text-muted-foreground">
                                    Successful job only
                                </small>
                            </div>
                        </Table.Cell>
                        <Table.Cell data-label="Inference">
                            <Badge variant="secondary">Not serving</Badge>
                        </Table.Cell>
                    </Table.Row>
                {/each}
            </Table.Body>
        </Table.Root>
    {:else}
        <EmptyState
            title={studio.filter
                ? "No matching recorded runs"
                : "No recorded cloud runs"}
            description="Imported training receipts will appear here."
        />
    {/if}
</div>
