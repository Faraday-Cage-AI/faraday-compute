<!--
    @component
    The latest recorded cloud training runs on the Overview. Each row opens its record;
    none of them serves a model.
-->
<script lang="ts">
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { managedMoney } from "#lib/features/training/managed.ts";
    import { openTrainingRecord } from "#lib/features/training/open.ts";
    import {
        belowBaseModel,
        type TrainingRecord,
    } from "#lib/features/training/records.ts";
    import { date } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";

    interface Props {
        records: TrainingRecord[];
    }

    let { records }: Props = $props();

    const studio = useStudio();
</script>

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
        {#each records as record (record.id)}
            {@const s = record.spec}
            {@const e = s.evaluation}
            <Table.Row>
                <Table.Cell data-wide>
                    <div class="flex flex-col items-start">
                        <Button
                            variant="link"
                            class="h-auto p-0 whitespace-normal"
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
                <Table.Cell data-label="Model" data-wide>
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
                            {managedMoney(s.training_compute_estimate_usd)}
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
