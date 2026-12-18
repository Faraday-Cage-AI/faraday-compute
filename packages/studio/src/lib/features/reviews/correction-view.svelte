<!--
    @component
    A correction: what changed, where it applies, its review and, while pending, the
    approve and reject actions for its displayed digest.
-->
<script lang="ts">
    import Identifier from "#lib/components/studio/identifier.svelte";
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import EventList, {
        type AuditEvent,
    } from "#lib/components/studio/event-list.svelte";
    import KeyValue from "#lib/components/studio/key-value.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { json } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { reviewCorrection } from "./forms.ts";
    import type { ReviewDecision } from "./logic.ts";
    import { openCorrection } from "./open.ts";
    import type { Correction } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let record = $state<Correction | null>(null);
    let error = $state("");
    let events = $state<AuditEvent[] | null>(null);

    const content = $derived(record?.content ?? {});
    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    async function load() {
        const correction = await studio.api<Correction>(
            `/v1/learning/corrections/${encodeURIComponent(id)}`,
        );
        if (!current()) return;
        record = correction;
        events = null;
        studio.selected = { type: "correction", id, record: correction };
        studio.retitleDetail(
            detail.key,
            correction.content?.lesson_key || id,
            "Correction",
        );
    }

    async function reopen() {
        if (studio.epoch !== epoch) return;
        if (studio.detail?.key === detail.key) await load();
        else if (record) openCorrection(studio, record);
    }

    function review(decision: ReviewDecision) {
        if (record) reviewCorrection(studio, record, decision, reopen);
    }

    async function auditTrail() {
        const result = await studio.api<AuditEvent[]>(
            `/v1/learning/events/${encodeURIComponent(id)}`,
        );
        if (current()) events = result;
    }

    onMount(() => {
        load().catch((reason: unknown) => {
            if (current())
                error =
                    reason instanceof Error ? reason.message : String(reason);
        });
    });
</script>

{#if error}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This correction could not be loaded.</Alert.Title>
        <Alert.Description>{error}</Alert.Description>
    </Alert.Root>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-1/3" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    <div class="flex flex-col gap-5">
        <div><StatusBadge status={record.status} /></div>
        <KeyValues>
            <KeyValue label="Workflow" value={content.workflow} />
            <KeyValue label="Scope">
                <span class="font-mono text-xs break-all">
                    {json(content.scope)}
                </span>
            </KeyValue>
            <KeyValue label="Input">
                <span class="whitespace-pre-wrap">{content.input ?? "—"}</span>
            </KeyValue>
            <KeyValue label="Source" value={content.source_ref} />
            <KeyValue label="Submitted by" value={content.submitted_by} />
            <KeyValue label="Digest">
                <Identifier label="digest" value={record.digest} />
            </KeyValue>
        </KeyValues>
        <div class="grid gap-4 sm:grid-cols-2">
            <section class="flex min-w-0 flex-col gap-2">
                <h3 class="text-sm font-medium">Original answer</h3>
                <CodeBlock
                    class="whitespace-pre-wrap"
                    code={content.original_output ?? ""}
                />
            </section>
            <section class="flex min-w-0 flex-col gap-2">
                <h3 class="text-sm font-medium">Corrected answer</h3>
                <CodeBlock
                    class="whitespace-pre-wrap"
                    code={content.corrected_output ?? ""}
                />
            </section>
        </div>
        <section class="flex flex-col gap-2">
            <h3 class="text-sm font-medium">Lesson</h3>
            <p class="text-sm whitespace-pre-wrap text-muted-foreground">
                {content.lesson ?? ""}
            </p>
            <h3 class="text-sm font-medium">Reason</h3>
            <p class="text-sm whitespace-pre-wrap text-muted-foreground">
                {content.reason ?? ""}
            </p>
        </section>
        {#if record.review}
            <KeyValues
                entries={[
                    ["Reviewer", record.review.reviewer],
                    ["Decision", record.review.decision],
                    ["Note", record.review.note || "—"],
                ]}
            />
        {/if}
        <div class="flex flex-wrap gap-2">
            {#if record.status === "pending"}
                <Button onclick={() => review("approve")}>
                    Approve correction
                </Button>
                <Button variant="destructive" onclick={() => review("reject")}>
                    Reject correction
                </Button>
            {/if}
            <ActionButton variant="outline" action={auditTrail}>
                Audit trail
            </ActionButton>
        </div>
        <div aria-live="polite" class="flex flex-col gap-3">
            {#if events}
                <h3 class="text-sm font-medium">Audit trail</h3>
                <EventList {events} />
            {/if}
        </div>
        <RawDetails value={record} />
    </div>
{/if}
