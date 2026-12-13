<!--
    @component
    An audit trail: each event's time, its action and any recorded detail as JSON, oldest
    first as the API returns them.
-->
<script lang="ts" module>
    /** One audit event, as plan and learning audit trails return them. */
    export interface AuditEvent {
        at?: string | null;
        action?: string | null;
        /** Older records name the event here instead of in `action`. */
        event?: string | null;
        detail?: unknown;
    }
</script>

<script lang="ts">
    import { json, labelStatus, timestamp } from "#lib/format/index.ts";

    let { events }: { events: readonly AuditEvent[] } = $props();
</script>

{#if events.length}
    <ol class="flex flex-col gap-3">
        {#each events as event, index (index)}
            <li
                class="grid gap-1 border-l-2 pl-3 sm:grid-cols-[11rem_minmax(0,1fr)]"
            >
                <time class="text-xs text-muted-foreground">
                    {timestamp(event.at)}
                </time>
                <div class="flex min-w-0 flex-col gap-1">
                    <p class="text-sm">
                        {labelStatus(event.action || event.event)}
                    </p>
                    {#if event.detail}
                        <p
                            class="font-mono text-xs break-all whitespace-pre-wrap text-muted-foreground"
                        >
                            {json(event.detail)}
                        </p>
                    {/if}
                </div>
            </li>
        {/each}
    </ol>
{:else}
    <p class="text-sm text-muted-foreground">No events recorded.</p>
{/if}
