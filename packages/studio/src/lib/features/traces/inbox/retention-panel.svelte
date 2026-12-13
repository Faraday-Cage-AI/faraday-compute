<!--
    @component
    Automatic cleanup of expired trace content: its state, backlog and last check, with a
    button that runs a check now. Renders nothing before the status is read.
-->
<script lang="ts">
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import Panel from "#lib/components/studio/panel.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { timestamp, type DateInput } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { checkTraceRetention } from "./actions.ts";
    import { retentionAttention, retentionLabels } from "./logic.ts";

    const studio = useStudio();

    interface Cleanup {
        checked_at?: DateInput;
        removed?: number;
    }

    const retention = $derived(studio.traceRetention);
    const attention = $derived(
        retentionAttention.includes(retention?.state ?? ""),
    );
    const inbox = $derived(retention?.inbox as { due?: number } | null);
    const last = $derived(retention?.last_cleanup as Cleanup | null);
    const warning = $derived(
        !retention
            ? ""
            : retention.state === "unavailable"
              ? "Could not verify cleanup status. Check your connection and the operator, then refresh."
              : !retention.storage_available
                ? "Cleanup could not read storage. Check the operator before relying on retention."
                : attention
                  ? "Automatic cleanup needs attention. Check operator storage and logs, then refresh. Expired records remain ineligible for review and export."
                  : "",
    );
</script>

{#if retention}
    <Panel title="Retention">
        {#snippet action()}
            <ActionButton
                variant="outline"
                disabled={retention.state === "checking"}
                action={() => checkTraceRetention(studio)}
            >
                Check now
            </ActionButton>
        {/snippet}
        <div class="flex flex-col gap-3 text-sm">
            <div>
                <StatusBadge
                    status={retentionLabels[retention.state] ?? retention.state}
                    tone={attention
                        ? "bad"
                        : retention.state === "waiting"
                          ? "good"
                          : "warn"}
                />
            </div>
            <p>
                Expired requests, replies, tool results, later outcomes and
                reviewed answers are removed automatically while this operator
                runs.
            </p>
            {#if inbox}
                <dl class="grid gap-3 sm:grid-cols-3">
                    <div class="flex flex-col gap-0.5">
                        <dt class="text-xs text-muted-foreground">
                            Waiting for cleanup
                        </dt>
                        <dd class="font-medium">{inbox.due}</dd>
                    </div>
                    <div class="flex flex-col gap-0.5">
                        <dt class="text-xs text-muted-foreground">
                            Last completed check
                        </dt>
                        <dd class="font-medium">
                            {last
                                ? timestamp(last.checked_at)
                                : "Not yet checked"}
                        </dd>
                    </div>
                    <div class="flex flex-col gap-0.5">
                        <dt class="text-xs text-muted-foreground">
                            Records cleaned in that check
                        </dt>
                        <dd class="font-medium">{last ? last.removed : "—"}</dd>
                    </div>
                </dl>
            {/if}
            {#if warning}
                <Alert.Root variant="destructive">
                    <TriangleAlertIcon />
                    <Alert.Title>{warning}</Alert.Title>
                </Alert.Root>
            {/if}
            <p class="text-xs text-muted-foreground">
                Checks every minute and clears a backlog in small batches.
                Minimal metadata and audit records remain. Downloaded copies,
                datasets, models and backups need separate retention controls.
                Status updates when you refresh.
            </p>
        </div>
    </Panel>
{/if}
