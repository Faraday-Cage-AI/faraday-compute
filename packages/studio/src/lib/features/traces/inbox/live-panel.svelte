<!--
    @component
    The trace inbox's live update status with its pause and resume button. While mounted
    it keeps the inbox watch running when it may, and checks again on returning to the
    inbox after a dialog, a hidden tab or an offline spell.
-->
<script lang="ts">
    import { onDestroy, untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { stopTraceWatch } from "../live.ts";
    import {
        syncTraceWatch,
        toggleTraceWatch,
        traceDialogOpen,
        traceLivePresentation,
        traceWatchLifecycle,
    } from "./watch.ts";

    const studio = useStudio();

    let hidden = $state(document.hidden);
    let online = $state(studio.env.online());

    const view = $derived(
        traceLivePresentation(studio, {
            hidden,
            online,
            dialog: traceDialogOpen(studio),
        }),
    );
    const current = $derived(!view.warning && view.title === "Live updates");

    let dialogWasOpen = false;
    $effect(() => {
        const dialog = traceDialogOpen(studio);
        const live = studio.traceLive;
        void [
            studio.page,
            studio.connected,
            studio.workspace,
            studio.checkingSession,
            studio.epoch,
            live.paused,
            live.history,
            live.phase,
            live.needsCheck,
            // A workspace refresh stops the watch, then records its trace read in
            // checkedAt when it succeeds or in traceRetention when it fails.
            live.checkedAt,
            studio.traceRetention,
            hidden,
            online,
        ];
        untrack(() => {
            if (dialogWasOpen && !dialog) traceWatchLifecycle(studio);
            else syncTraceWatch(studio);
            dialogWasOpen = dialog;
        });
    });

    onDestroy(() => stopTraceWatch(studio));

    function returned() {
        hidden = document.hidden;
        online = studio.env.online();
        traceWatchLifecycle(studio);
    }
</script>

<svelte:document onvisibilitychange={returned} />
<svelte:window ononline={returned} onoffline={returned} />

{#if studio.connected}
    <div
        id="trace-live"
        data-state={view.warning ? "warning" : current ? "current" : "paused"}
        class={cn(
            "flex items-center justify-between gap-3",
            !current && "flex-wrap rounded-lg border px-4 py-3",
            view.warning && "border-warning/50 bg-warning-soft/40",
        )}
    >
        <div
            role="status"
            class="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1"
        >
            <strong class="inline-flex items-center gap-2 text-sm font-medium">
                {#if current}<span class="size-1.5 rounded-full bg-success"
                    ></span>{/if}{view.title}
            </strong>
            <p class="text-xs text-muted-foreground">{view.detail}</p>
        </div>
        <Button
            variant="ghost"
            size="sm"
            onclick={() => toggleTraceWatch(studio)}
        >
            {view.action}
        </Button>
    </div>
{/if}
