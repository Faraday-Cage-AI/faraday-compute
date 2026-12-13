<!--
    @component
    Whether the comparison worker can take a new comparison: running and accepting,
    full, or unavailable. Existing reports stay readable either way.
-->
<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import type { EnvironmentWorker } from "../types.ts";
    import { workerStatus } from "./list.ts";
    import { refreshEnvironmentWorker } from "./worker.ts";

    interface Props {
        worker: EnvironmentWorker | null;
        /** Leaves out the Refresh status button. */
        compact?: boolean;
    }

    let { worker, compact = false }: Props = $props();

    const studio = useStudio();
    const status = $derived(
        workerStatus(worker, {
            workspace: Boolean(studio.workspace),
            checkingSession: studio.checkingSession,
            connectionIssue: studio.connectionIssue,
            connected: studio.connected,
        }),
    );
</script>

{#if status.state === "loading" || status.state === "signed-out"}
    <p class="text-sm text-muted-foreground">{status.detail}</p>
{:else}
    <section
        aria-label="Comparison availability"
        data-worker-state={status.state}
        class={cn(
            "flex flex-wrap items-start justify-between gap-3 rounded-lg border p-3",
            status.state === "unavailable" &&
                "border-warning bg-warning-soft/40",
        )}
    >
        <div class="flex min-w-0 flex-col gap-1">
            <strong class="text-sm font-medium">{status.title}</strong>
            <p class="text-sm">{status.detail}</p>
            <small class="text-xs text-muted-foreground">
                Checked {status.checkedAt
                    ? timestamp(status.checkedAt)
                    : "status unavailable"}. One comparison runs at a time.
                Availability can change.
            </small>
        </div>
        {#if !compact}
            <ActionButton
                variant="ghost"
                size="sm"
                action={() => refreshEnvironmentWorker(studio)}
            >
                Refresh status
            </ActionButton>
        {/if}
    </section>
{/if}
