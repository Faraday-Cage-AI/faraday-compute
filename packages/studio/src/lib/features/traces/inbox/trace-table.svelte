<!--
    @component
    The loaded traces that match `studio.filter`, with pending reviews first.
    Rows are keyed by trace, so a live update keeps focus on the row a person is using.
-->
<script lang="ts">
    import InboxIcon from "@lucide/svelte/icons/inbox";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { date, filtered, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openTrace } from "../open.ts";
    import type { TraceRecord } from "../types.ts";
    import { needsReview, traceSearchText, traceTitle } from "./logic.ts";

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));

    const items = $derived(
        [
            ...filtered(
                studio.traces.items,
                (r) =>
                    traceSearchText(r) +
                    " " +
                    (r.body.model ? modelLabel(String(r.body.model)) : ""),
                studio.filter,
            ),
        ].sort((a, b) => Number(needsReview(b)) - Number(needsReview(a))),
    );

    const comparisonLabel = (record: TraceRecord) => {
        const split = (record.comparison as { split?: unknown }).split;
        return split === "test"
            ? "Test comparison"
            : split === "dev"
              ? "Development comparison"
              : "Provenance unavailable";
    };
</script>

{#if items.length}
    <Table.Root data-stacked>
        <Table.Header>
            <Table.Row>
                <Table.Head>Recorded work</Table.Head>
                <Table.Head>Source</Table.Head>
                <Table.Head>Review</Table.Head>
                <Table.Head>Recorded</Table.Head>
                <Table.Head><span class="sr-only">Actions</span></Table.Head>
            </Table.Row>
        </Table.Header>
        <Table.Body>
            {#each items as record (record.id)}
                {@const body = record.body}
                {@const title = traceTitle(record)}
                <Table.Row>
                    <Table.Cell data-wide>
                        <div class="flex flex-col items-start">
                            <Button
                                variant="link"
                                class="h-auto px-0 whitespace-normal"
                                data-id={record.id}
                                data-action="open"
                                onclick={() =>
                                    openTrace(studio, { id: record.id, title })}
                            >
                                {title}
                            </Button>
                            <small class="text-xs text-muted-foreground">
                                {body.operation
                                    ? `${String(body.workflow)} · `
                                    : ""}{record.project} · {short(
                                    record.trace_id,
                                )}
                            </small>
                            {#if record.status === "metadata_only"}<small
                                    class="text-xs text-muted-foreground"
                                >
                                    Activity only · No answer saved
                                </small>{/if}
                        </div>
                    </Table.Cell>
                    <Table.Cell data-label="Source">
                        <div class="flex flex-col">
                            <span>{String(body.source_kind ?? "")}</span>
                            <small class="text-xs text-muted-foreground">
                                {body.model
                                    ? modelLabel(String(body.model))
                                    : "No model recorded"}
                            </small>
                        </div>
                    </Table.Cell>
                    <Table.Cell data-label="Review">
                        <div class="flex flex-wrap gap-1">
                            <StatusBadge status={record.status} />
                            <StatusBadge status={body.evidence_kind} />
                            {#if record.comparison}
                                <StatusBadge
                                    status={comparisonLabel(record)}
                                    tone="warn"
                                />
                            {/if}
                        </div>
                    </Table.Cell>
                    <Table.Cell data-label="Recorded">
                        <div class="flex flex-col">
                            <span>{date(record.created_at as string)}</span>
                            <small class="text-xs text-muted-foreground">
                                Expires {date(record.expires_at as string)}
                            </small>
                        </div>
                    </Table.Cell>
                    <Table.Cell data-wide class="text-right">
                        <Button
                            variant="ghost"
                            size="sm"
                            data-id={record.id}
                            data-action="review"
                            aria-label="{record.status === 'pending' &&
                            !record.comparison
                                ? 'Review trace'
                                : 'Open trace'} {title}"
                            onclick={() =>
                                openTrace(studio, { id: record.id, title })}
                        >
                            {needsReview(record)
                                ? "Review trace"
                                : "Open trace"}
                        </Button>
                    </Table.Cell>
                </Table.Row>
            {/each}
        </Table.Body>
    </Table.Root>
{:else if studio.filter}
    <EmptyState
        title="No matching traces"
        description="Try another operation, workflow or project."
        icon={InboxIcon}
    />
{:else}
    <EmptyState
        title="Bring one useful example"
        description="Try a synthetic order with a wrong answer, or record a trace from your application."
        icon={InboxIcon}
    />
{/if}
