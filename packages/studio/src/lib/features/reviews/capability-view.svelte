<!--
    @component
    A lesson set version: its reviewed lessons, comparison reports and the actions that
    export, preview, compare, activate or withdraw it.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import DownloadIcon from "@lucide/svelte/icons/download";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import Identifier from "#lib/components/studio/identifier.svelte";
    import EventList, {
        type AuditEvent,
    } from "#lib/components/studio/event-list.svelte";
    import KeyValue from "#lib/components/studio/key-value.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import ReportTable from "#lib/features/evaluations/report-table.svelte";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        activateCapability,
        deactivateCapability,
        previewCapability,
        type ContextResult,
    } from "./forms.ts";
    import {
        bundleFilename,
        capabilityLabel,
        capabilityReports,
    } from "./logic.ts";
    import { openCapability, openCompareHelp } from "./open.ts";
    import type { Capability } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    type Output =
        | { kind: "events"; events: AuditEvent[] }
        | { kind: "context"; result: ContextResult };

    let record = $state<Capability | null>(null);
    let error = $state("");
    let output = $state<Output | null>(null);

    const content = $derived(record?.content ?? {});
    const lessons = $derived(content.lessons ?? []);
    const matching = $derived(
        output?.kind === "context" ? (output.result.lessons ?? []) : null,
    );
    const shownLessons = $derived(matching ?? lessons);
    const reports = $derived(capabilityReports(studio.reports, id));
    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    async function load() {
        const capability = await studio.api<Capability>(
            `/v1/learning/capabilities/${encodeURIComponent(id)}`,
        );
        if (!current()) return;
        record = capability;
        output = null;
        studio.selected = { type: "capability", id, record: capability };
        studio.retitleDetail(
            detail.key,
            capability.content?.name || id,
            capabilityLabel(capability),
        );
    }

    async function reopen() {
        if (studio.epoch !== epoch) return;
        if (studio.detail?.key === detail.key) await load();
        else if (record) openCapability(studio, record);
    }

    async function download() {
        if (!record) return;
        const capability = record;
        const blob = await studio.api<Blob>(
            `/v1/learning/capabilities/${encodeURIComponent(id)}/export`,
            { blob: true },
        );
        if (current()) studio.saveBlob(blob, bundleFilename(capability));
    }

    function preview(active: boolean) {
        if (!record) return;
        previewCapability(studio, record, active, (result) => {
            if (current()) output = { kind: "context", result };
        });
    }

    async function auditTrail() {
        const events = await studio.api<AuditEvent[]>(
            `/v1/learning/events/${encodeURIComponent(id)}`,
        );
        if (current()) output = { kind: "events", events };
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
        <Alert.Title>This lesson set could not be loaded.</Alert.Title>
        <Alert.Description>{error}</Alert.Description>
    </Alert.Root>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-1/3" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const capability = record}
    <div class="flex flex-col gap-5">
        <div><StatusBadge status={capability.status} /></div>
        <KeyValues>
            <KeyValue label="Workflow" value={content.workflow} />
            <KeyValue label="Digest">
                <Identifier label="digest" value={capability.digest} />
            </KeyValue>
            <KeyValue label="Created" value={timestamp(content.created_at)} />
            <KeyValue label="Lessons" value={lessons.length} />
        </KeyValues>
        <div class="flex flex-wrap gap-2">
            <ActionButton variant="outline" action={download}>
                <DownloadIcon data-icon="inline-start" />
                Download bundle
            </ActionButton>
            <Button variant="outline" onclick={() => preview(false)}>
                Preview scope
            </Button>
            <Button variant="outline" onclick={() => preview(true)}>
                Resolve active context
            </Button>
            <Button
                variant="outline"
                onclick={() => openCompareHelp(studio, id)}
            >
                Compare models
            </Button>
            <ActionButton variant="outline" action={auditTrail}>
                Audit trail
            </ActionButton>
        </div>
        <div aria-live="polite" class="flex flex-col gap-3">
            {#if output?.kind === "events"}
                <h3 class="text-sm font-medium">Audit trail</h3>
                <EventList events={output.events} />
            {/if}
        </div>
        <section class="flex flex-col gap-3">
            {#if output?.kind === "context"}
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <h3 class="text-sm font-medium">
                        {shownLessons.length} matching {shownLessons.length ===
                        1
                            ? "lesson"
                            : "lessons"}
                    </h3>
                    <Button
                        size="sm"
                        variant="ghost"
                        onclick={() => (output = null)}
                    >
                        Show all lessons
                    </Button>
                </div>
                <RawDetails
                    title="Matching lesson data"
                    value={output.result}
                />
            {:else}
                <h3 class="text-sm font-medium">Reviewed lessons</h3>
            {/if}
            {#each shownLessons as lesson, index (index)}
                <Card.Root size="sm">
                    <Card.Header>
                        <Card.Title><h4>{lesson.key}</h4></Card.Title>
                        <Card.Description class="whitespace-pre-wrap">
                            {lesson.lesson}
                        </Card.Description>
                    </Card.Header>
                    {#if lesson.scope && Object.keys(lesson.scope).length}
                        <Card.Content>
                            <dl class="flex flex-wrap gap-x-5 gap-y-1 text-xs">
                                {#each Object.entries(lesson.scope) as [field, value] (field)}
                                    <div class="flex gap-1 wrap-anywhere">
                                        <dt class="text-muted-foreground">
                                            {field}
                                        </dt>
                                        <dd>{value}</dd>
                                    </div>
                                {/each}
                            </dl>
                        </Card.Content>
                    {/if}
                    <Card.Footer>
                        <p class="text-xs text-muted-foreground">
                            Source: {lesson.source_ref} · Reviewed by {lesson
                                .review?.reviewer}
                        </p>
                    </Card.Footer>
                </Card.Root>
            {/each}
        </section>
        <section class="flex flex-col gap-3">
            <h3 class="text-sm font-medium">Comparison reports</h3>
            <ReportTable {reports} capability={id} />
        </section>
        {#if capability.status === "draft" || capability.status === "active"}
            <div class="flex flex-wrap gap-2">
                {#if capability.status === "draft"}
                    <Button
                        onclick={() =>
                            activateCapability(studio, capability, reopen)}
                    >
                        Activate version
                    </Button>
                {:else}
                    <Button
                        variant="destructive"
                        onclick={() =>
                            deactivateCapability(studio, capability, reopen)}
                    >
                        Withdraw version
                    </Button>
                {/if}
            </div>
        {/if}
        <p class="text-xs text-muted-foreground">
            Activation requires a passing HTTP comparison on customer-labeled
            data. It updates scoped guidance, not model traffic.
        </p>
        <RawDetails value={capability} />
    </div>
{/if}
