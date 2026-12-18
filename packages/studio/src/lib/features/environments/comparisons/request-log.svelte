<!--
    @component
    A report's request costs and the latest ten request attempts, newest first. Each
    attempt opens its evidence. Shows metadata only; an attempt ID alone does not prove
    a model call or charge.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { budgetMoney, short, timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openComparisonRequest } from "../open.ts";
    import { comparisonRequestStatus } from "./messages.ts";
    import type { ComparisonReport, RequestEvidence } from "./types.ts";

    let { report }: { report: ComparisonReport } = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const entries = $derived(report.request_evidence ?? []);
    const latest = $derived(entries.slice(-10).reverse());
    const costs = $derived(report.request_costs);

    function held(entry: RequestEvidence): string {
        if (entry.budget) return budgetMoney(entry.budget.held_usd);
        return entry.status === "blocked" ? "None reserved" : "Unknown";
    }
</script>

{#if costs}
    <div class="flex flex-col gap-2 text-sm">
        <KeyValues
            entries={[
                ["Recorded holds", budgetMoney(costs.held_usd)],
                ["Recorded charges", budgetMoney(costs.recorded_charges_usd)],
                ["Awaiting charge review", costs.awaiting_charge_review],
            ]}
        />
        <p class="text-xs text-muted-foreground">
            Charges are recorded by your operator, not verified against a
            provider bill. Estimates never release holds. Ledger checked {timestamp(
                report.evidence_checked_at,
            )}.
        </p>
        {#if costs.unrecorded_accounting}
            <p class="text-muted-foreground">
                {costs.unrecorded_accounting} attempt(s) have incomplete ledger or
                budget evidence. The recorded totals above do not establish their
                cost.
            </p>
        {/if}
        <h3 data-request-log tabindex="-1" class="font-medium outline-none">
            Request log
        </h3>
        {#if entries.length}
            <Table.Root aria-label="Request log" data-stacked>
                <Table.Header>
                    <Table.Row>
                        <Table.Head>Endpoint / step</Table.Head>
                        <Table.Head>Request state</Table.Head>
                        <Table.Head>Held</Table.Head>
                        <Table.Head>
                            <span class="sr-only">Actions</span>
                        </Table.Head>
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {#each latest as entry (entry.id)}
                        <Table.Row>
                            <Table.Cell data-wide>
                                <span class="block">
                                    {entry.endpoint
                                        ? modelLabel(entry.endpoint)
                                        : "Not recorded"}
                                </span>
                                <small class="text-xs text-muted-foreground">
                                    {entry.step
                                        ? `Step ${entry.step} · `
                                        : ""}{entry.task_id
                                        ? short(entry.task_id)
                                        : "Task not recorded"}
                                </small>
                            </Table.Cell>
                            <Table.Cell data-label="Request state">
                                {comparisonRequestStatus(entry)}
                            </Table.Cell>
                            <Table.Cell data-label="Held">
                                {held(entry)}
                            </Table.Cell>
                            <Table.Cell data-wide>
                                <Button
                                    variant="link"
                                    size="sm"
                                    class="h-auto px-0"
                                    onclick={() =>
                                        report.id &&
                                        openComparisonRequest(
                                            studio,
                                            report.id,
                                            entry.id,
                                        )}
                                >
                                    Inspect request
                                </Button>
                            </Table.Cell>
                        </Table.Row>
                    {/each}
                </Table.Body>
            </Table.Root>
            <p class="text-xs text-muted-foreground">
                Latest {Math.min(10, entries.length)} of {entries.length} recorded
                attempts. Download the report for the full log. An attempt ID alone
                does not prove a model call or charge.
            </p>
        {:else}
            <p class="text-xs text-muted-foreground">
                No request attempts recorded.
            </p>
        {/if}
    </div>
{/if}
