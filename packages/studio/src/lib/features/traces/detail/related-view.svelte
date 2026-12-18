<!--
    @component
    The recorded steps of one request across services, parents before their children,
    with warnings when the view is partial or the parent links are inconsistent.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { openTraceLinkedGuide } from "../guides/index.ts";
    import { openTrace } from "../open.ts";
    import {
        readTraceRelated,
        traceLinkRows,
        traceRelatedWarnings,
        traceRelation,
    } from "./related.ts";
    import type { TraceRelated } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const id = $derived(detail.params?.id ?? "");

    let data = $state<TraceRelated | null>(null);
    let error = $state("");
    let loading = $state(true);
    let mounted = true;

    const rows = $derived(data ? traceLinkRows(data) : []);
    const stepNames = $derived(
        new Map(rows.map(({ item }, i) => [item.span_id, "step " + (i + 1)])),
    );
    const cycles = $derived(new Set(data?.cycle_spans ?? []));
    const warnings = $derived(data ? traceRelatedWarnings(data) : []);
    const sources = $derived(
        new Set(rows.map((row) => row.item.source_ref)).size,
    );
    const indent = ["", "pl-4", "pl-8", "pl-12"];

    async function load() {
        loading = true;
        const result = await readTraceRelated(
            studio,
            id,
            detail.key,
            () => mounted,
        );
        if (!result) return;
        loading = false;
        if ("error" in result) {
            error = result.error;
            data = null;
        } else {
            error = "";
            data = result.data;
        }
    }

    onMount(() => {
        void load();
        return () => {
            mounted = false;
        };
    });
</script>

{#if loading}
    <p role="status" class="text-sm text-muted-foreground">
        Loading recorded steps…
    </p>
{:else if error}
    <div class="flex flex-col gap-3">
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Description>{error}</Alert.Description>
        </Alert.Root>
        <div><ActionButton action={load}>Try again</ActionButton></div>
    </div>
{:else if data && !data.context}
    <div class="flex flex-col gap-3">
        <p class="rounded-md bg-muted p-3 text-sm">
            This capture has no parent information. Older captures stay
            available as individual records.
        </p>
        <div>
            <Button
                variant="outline"
                onclick={() => openTraceLinkedGuide(studio)}
            >
                Connect services
            </Button>
        </div>
    </div>
{:else if data?.context}
    {@const anchor = data.anchor_id}
    <div class="flex flex-col gap-4">
        <section
            class="flex flex-col gap-2 rounded-md border p-3 sm:flex-row sm:items-center"
        >
            <div class="flex min-w-0 flex-1 flex-col gap-1">
                <span
                    class="text-xs font-medium tracking-wide text-muted-foreground uppercase"
                >
                    One request
                </span>
                <h3 class="text-sm font-medium">
                    {rows.length} recorded {rows.length === 1
                        ? "step"
                        : "steps"}
                </h3>
                <p class="text-sm text-muted-foreground">
                    {data.project} · {data.evidence_kind} · {sources} source references
                </p>
            </div>
        </section>
        {#each warnings as warning (warning)}
            <Alert.Root role="status">
                <TriangleAlertIcon />
                <Alert.Description>{warning}</Alert.Description>
            </Alert.Root>
        {/each}
        <ol class="flex flex-col gap-2" aria-label="Related request steps">
            {#each rows as row, index (row.item.span_id)}
                {@const item = row.item}
                {@const selected = item.id === anchor}
                <li
                    class={cn(indent[Math.min(row.depth, 3)])}
                    data-depth={row.depth}
                >
                    <div
                        class={cn(
                            "flex flex-col gap-2 rounded-md border p-2 sm:flex-row sm:items-start",
                            selected && "border-primary",
                        )}
                        aria-current={selected ? "true" : undefined}
                    >
                        <div class="flex min-w-0 flex-1 flex-col gap-1">
                            <div class="flex flex-wrap items-center gap-2">
                                <Button
                                    variant="link"
                                    class="h-auto px-0"
                                    onclick={() =>
                                        openTrace(studio, {
                                            id: item.id,
                                            title:
                                                item.operation || item.workflow,
                                        })}
                                >
                                    {item.operation || item.workflow}
                                </Button>
                                {#if selected}
                                    <Badge variant="outline">Selected</Badge>
                                {/if}
                            </div>
                            <p class="text-sm text-muted-foreground">
                                {item.operation
                                    ? `${item.workflow} · `
                                    : ""}{item.source_kind}
                                · {item.source_ref}
                            </p>
                            <div
                                class="flex flex-wrap gap-2 text-xs text-muted-foreground"
                            >
                                <span>Step {index + 1}</span>
                                <span>
                                    {traceRelation(row, cycles, stepNames)}
                                </span>
                                {#if item.model}<span>
                                        {modelLabel(item.model)}
                                    </span>{/if}
                            </div>
                        </div>
                        <div class="flex flex-wrap items-center gap-1">
                            <strong class="text-sm">
                                {item.duration_ms == null
                                    ? "No timing"
                                    : `${item.duration_ms} ms`}
                            </strong>
                            <StatusBadge status={item.outcome} />
                            <StatusBadge status={item.status} />
                        </div>
                    </div>
                </li>
            {/each}
        </ol>
        <details class="text-sm">
            <summary class="cursor-pointer font-medium">
                Request and step IDs
            </summary>
            <div
                class="mt-2 grid gap-2 rounded-lg border p-3 text-xs break-all"
            >
                <div>Request · <code>{data.context.trace_id}</code></div>
                {#each rows as { item }, index (item.span_id)}
                    <div>
                        Step {index + 1} · <code>{item.span_id}</code>
                        {#if item.parent_span_id}
                            · Parent <code>{item.parent_span_id}</code>{/if}
                        {#if item.code_revision}
                            · Code <code>{item.code_revision}</code>{/if}
                    </div>
                {/each}
            </div>
        </details>
        <p class="text-xs text-muted-foreground">
            Services report their own links. Times can overlap. Each step needs
            separate training approval.
        </p>
        <div class="flex flex-wrap gap-2">
            <Button
                variant="outline"
                onclick={() => openTrace(studio, { id: anchor })}
            >
                Back to capture
            </Button>
            <Button
                variant="ghost"
                onclick={() => openTraceLinkedGuide(studio)}
            >
                Connect another service
            </Button>
        </div>
    </div>
{/if}
