<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import ClipboardCheckIcon from "@lucide/svelte/icons/clipboard-check";
    import DatabaseIcon from "@lucide/svelte/icons/database";
    import InboxIcon from "@lucide/svelte/icons/inbox";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import FilterInput from "#lib/components/studio/filter-input.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import Panel from "#lib/components/studio/panel.svelte";
    import StatCard from "#lib/components/studio/stat-card.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import TraceCredentialsPanel from "#lib/features/traces/credentials/trace-credentials-panel.svelte";
    import {
        openTraceLinkedGuide,
        openTraceOtelGuide,
        openTraceSdkGuide,
    } from "#lib/features/traces/guides/index.ts";
    import { tryTraceExample } from "#lib/features/traces/inbox/actions.ts";
    import DeliverySummary from "#lib/features/traces/inbox/delivery-summary.svelte";
    import { exportTraces } from "#lib/features/traces/inbox/export-form.ts";
    import LivePanel from "#lib/features/traces/inbox/live-panel.svelte";
    import { loadMoreTraces } from "#lib/features/traces/inbox/load-more.ts";
    import {
        retentionAttention,
        traceCounts,
    } from "#lib/features/traces/inbox/logic.ts";
    import RetentionPanel from "#lib/features/traces/inbox/retention-panel.svelte";
    import TraceTable from "#lib/features/traces/inbox/trace-table.svelte";
    import {
        openRecordTrace,
        planTraceEnvironment,
    } from "#lib/features/traces/open.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";

    const studio = useStudio();

    const traces = $derived(studio.traces);
    const counts = $derived(traceCounts(traces.items));
    const integrityErrors = $derived(traces.errors?.length ?? 0);
</script>

{#snippet actions()}
    <ActionButton action={() => openRecordTrace(studio)}>
        Record a trace
    </ActionButton>
    <ActionButton variant="outline" action={() => tryTraceExample(studio)}>
        Try an example
    </ActionButton>
{/snippet}

<div class="flex flex-col gap-4">
    <PageHeading title="Trace inbox" {actions} />
    <LivePanel />

    {#if retentionAttention.includes(studio.traceRetention?.state ?? "")}
        <Alert.Root variant="destructive" role="status">
            <TriangleAlertIcon />
            <Alert.Title>
                Automatic trace cleanup needs attention. Check the Retention
                panel before relying on data expiry.
            </Alert.Title>
        </Alert.Root>
    {/if}
    {#if integrityErrors}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>
                {integrityErrors} traces failed integrity checks and were excluded.
                Ask the operator to inspect the store.
            </Alert.Title>
        </Alert.Root>
    {/if}

    <div class="grid grid-cols-3 gap-2 sm:gap-3">
        <StatCard
            compact
            label="Needs review"
            value={counts.review}
            note="Open a row marked Review trace"
            icon={InboxIcon}
        />
        <StatCard
            compact
            label="Approved"
            value={counts.approved}
            note="Ready for export checks"
            icon={ClipboardCheckIcon}
        />
        <StatCard
            compact
            label="Metadata only"
            value={counts.metadata}
            note="No request or response content"
            icon={DatabaseIcon}
        />
    </div>

    <Panel title="Recorded work" count={traces.items.length}>
        {#snippet action()}
            {#if traces.items.length}
                <div class="flex flex-wrap gap-2">
                    <ActionButton action={() => planTraceEnvironment(studio)}>
                        Build environment
                    </ActionButton>
                    <ActionButton
                        variant="outline"
                        action={() => exportTraces(studio)}
                    >
                        Export examples
                    </ActionButton>
                </div>
            {/if}
        {/snippet}
        <div class="flex flex-col gap-3">
            <div class="flex flex-col gap-1">
                <FilterInput
                    placeholder="Filter by operation, workflow or project"
                    class="sm:max-w-md"
                />
                <p class="text-xs text-muted-foreground">
                    Search and counts cover the loaded traces{traces.next_cursor
                        ? "; older records are available below"
                        : ""}.
                </p>
            </div>
            <TraceTable />
            {#if traces.next_cursor}
                <div>
                    <ActionButton
                        variant="outline"
                        action={() => loadMoreTraces(studio)}
                    >
                        Load more traces
                    </ActionButton>
                </div>
            {/if}
        </div>
    </Panel>

    <RetentionPanel />
    <DeliverySummary />
    <TraceCredentialsPanel />

    <Collapsible.Root class="border-t pt-3">
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/capture -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/capture:rotate-90"
            />
            Capture and retention
        </Collapsible.Trigger>
        <Collapsible.Content>
            <p class="pt-2 text-sm text-muted-foreground">
                Content capture requires permission for each workload or
                endpoint. Downloaded copies and backups have separate retention
                controls.
            </p>
        </Collapsible.Content>
    </Collapsible.Root>

    <div class="flex flex-wrap gap-2">
        <Button variant="ghost" onclick={() => openTraceSdkGuide(studio)}>
            Capture from code or the CLI
        </Button>
        <Button variant="ghost" onclick={() => openTraceLinkedGuide(studio)}>
            Connect services
        </Button>
        <Button variant="ghost" onclick={() => openTraceOtelGuide(studio)}>
            Use OpenTelemetry
        </Button>
    </div>
</div>
