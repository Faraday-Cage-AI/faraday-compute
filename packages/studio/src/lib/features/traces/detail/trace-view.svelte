<!--
    @component
    A captured trace for review: its metadata, content, tool steps, review and later
    outcomes, with the actions to approve, reject or withdraw it.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openTrace, openTraceImpact } from "../open.ts";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { needsReview, traceTitle as inboxTitle } from "../inbox/logic.ts";
    import { tryTraceExample } from "../inbox/actions.ts";
    import { traceOutcomeSummary } from "./outcome-form.ts";
    import ComparisonSource from "./comparison-source.svelte";
    import LinkCard from "./link-card.svelte";
    import Outcomes from "./outcomes.svelte";
    import { reviewTrace, type TraceDecision } from "./review-form.ts";
    import ToolSteps from "./tool-steps.svelte";
    import {
        canApproveTrace,
        errorMessage,
        readGuard,
        readTrace,
        traceAvailable,
        traceTitle,
    } from "./trace.ts";
    import type { TraceDetail } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let record = $state<TraceDetail | null>(null);
    let error = $state("");
    let mounted = true;

    const next = $derived(studio.traces.items.find(needsReview));
    const content = $derived(
        record?.status === "metadata_only"
            ? null
            : (record?.body.content ?? null),
    );
    const actionable = $derived(record?.status === "pending");
    const approvable = $derived(record ? canApproveTrace(record) : false);

    async function load() {
        const current = readGuard(studio, detail.key, () => mounted);
        const trace = await readTrace(studio, id);
        if (!current()) return;
        record = trace;
        studio.selected = { type: "trace", id, record: trace };
        studio.retitleDetail(detail.key, traceTitle(trace), "Trace review");
    }

    async function reopen() {
        if (studio.epoch !== epoch) return;
        if (mounted && studio.detail?.key === detail.key) await load();
        else if (record)
            openTrace(studio, { id: record.id, title: traceTitle(record) });
    }

    function review(decision: TraceDecision) {
        if (record) reviewTrace(studio, record, decision, reopen);
    }

    onMount(() => {
        const current = readGuard(studio, detail.key, () => mounted);
        load().catch((reason: unknown) => {
            if (current()) error = errorMessage(reason);
        });
        return () => {
            mounted = false;
        };
    });
</script>

{#if error}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This trace could not be loaded.</Alert.Title>
        <Alert.Description>{error}</Alert.Description>
    </Alert.Root>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-1/3" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const body = record.body}
    {@const results = traceOutcomeSummary(record)}
    <div class="flex flex-col gap-5">
        <div class="flex flex-wrap gap-1">
            <StatusBadge status={record.status} />
            <StatusBadge status={body.evidence_kind} />
            <StatusBadge status={body.outcome} />
        </div>
        {#if record.comparison}
            <ComparisonSource source={record.comparison} />
        {/if}
        {#if content}
            <div class="grid gap-4 sm:grid-cols-2">
                <section class="flex min-w-0 flex-col gap-2">
                    <h3 class="text-sm font-medium">Request</h3>
                    <CodeBlock
                        class="whitespace-pre-wrap"
                        code={content.input || "Not captured"}
                    />
                </section>
                <section class="flex min-w-0 flex-col gap-2">
                    <h3 class="text-sm font-medium">Recorded answer</h3>
                    <CodeBlock
                        class="whitespace-pre-wrap"
                        code={content.output || "Not captured"}
                    />
                </section>
            </div>
            <ToolSteps calls={content.calls} />
        {:else if record.status === "metadata_only"}
            <section
                class="flex flex-col items-start gap-2 rounded-lg border bg-muted/40 p-4 text-sm"
            >
                <h3 class="font-medium">Activity log · No answer to review</h3>
                <p class="text-muted-foreground">
                    Only metadata was recorded. {body.outcome === "completed"
                        ? "Completed means the operation finished. "
                        : ""}This log has no saved request or answer, so it
                    can’t train a model.
                </p>
                {#if next}
                    {@const pending = next}
                    <Button
                        class="mt-1 h-auto max-w-full break-all whitespace-normal"
                        onclick={() =>
                            openTrace(studio, {
                                id: pending.id,
                                title: inboxTitle(pending),
                            })}
                    >
                        Review {inboxTitle(pending)} →
                    </Button>
                {:else}
                    <p>
                        Try a synthetic order with a wrong answer. This adds one
                        example to the inbox.
                    </p>
                    <ActionButton action={() => tryTraceExample(studio)}>
                        Try an example
                    </ActionButton>
                {/if}
            </section>
        {:else}
            <p class="rounded-md bg-muted p-3 text-sm">
                Content is no longer available. Future exports are blocked.
            </p>
        {/if}
        {#if record.redactions}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Description>
                    {record.redactions} common-secret matches were removed. Review
                    the source and submit a sanitized capture before approving an
                    example.
                </Alert.Description>
            </Alert.Root>
        {/if}
        {#if record.review}
            <section class="flex flex-col gap-2">
                <h3 class="text-sm font-medium">
                    {record.status === "approved"
                        ? "Reviewed answer"
                        : "Review"}
                </h3>
                {#if record.review.expected}
                    <CodeBlock
                        class="whitespace-pre-wrap"
                        code={record.review.expected}
                    />
                {/if}
                <p class="text-xs text-muted-foreground">
                    {record.review.actor} · {record.review.review_ref}
                </p>
            </section>
        {/if}
        {#if record.status !== "metadata_only" || results.canAdd || results.items.length}
            <Outcomes {record} {reopen} />
        {/if}
        {#if actionable && !approvable && !record.comparison}
            <p class="text-sm text-muted-foreground">
                Approval requires a complete, sanitized capture with request
                content. You can reject this example or submit a new capture.
            </p>
        {/if}
        <div class="flex flex-wrap gap-2">
            {#if approvable}
                <Button onclick={() => review("approve")}>
                    Write reviewed answer
                </Button>
            {/if}
            {#if actionable}
                <Button variant="outline" onclick={() => review("reject")}>
                    Reject example
                </Button>
            {/if}
            {#if traceAvailable(record.status)}
                {@const traceId = record.id}
                <Button
                    variant="ghost"
                    onclick={() => openTraceImpact(studio, traceId)}
                >
                    Withdraw trace
                </Button>
            {/if}
        </div>
        <details class="rounded-lg border px-3 py-2 text-sm">
            <summary class="cursor-pointer font-medium">
                Capture details
            </summary>
            <div class="mt-3">
                <KeyValues
                    entries={[
                        ["Trace ID", record.trace_id],
                        ...(body.context
                            ? [["Request ID", body.context.trace_id] as const]
                            : []),
                        ["Project", record.project],
                        ["Workflow", body.workflow],
                        ["Operation", body.operation || "Not recorded"],
                        ["Source", body.source_kind],
                        ["Reference", body.source_ref],
                        ["Code revision", body.code_revision || "Not recorded"],
                        [
                            "Duration",
                            body.duration_ms == null
                                ? "Not recorded"
                                : `${body.duration_ms} ms`,
                        ],
                        ["Expires", timestamp(record.expires_at)],
                    ]}
                />
            </div>
        </details>
        <LinkCard {record} />
        {#if body.consent}
            <RawDetails value={body.consent} title="Capture permissions" />
        {/if}
        {#if record.export_ids?.length}
            <section class="flex flex-col gap-2">
                <h3 class="text-sm font-medium">
                    Exports containing this trace
                </h3>
                <p class="text-xs text-muted-foreground">
                    Copies already downloaded require separate review or
                    removal.
                </p>
                <ul class="flex flex-col gap-1">
                    {#each record.export_ids as exportId (exportId)}
                        <li class="font-mono text-xs break-all">{exportId}</li>
                    {/each}
                </ul>
            </section>
        {/if}
        <div>
            {#if record}
                {@const traceId = record.id}
                <Button
                    variant="outline"
                    onclick={() => openTraceImpact(studio, traceId)}
                >
                    Where this trace is used
                </Button>
            {/if}
        </div>
        <RawDetails value={record.events ?? []} title="History" />
    </div>
{/if}
