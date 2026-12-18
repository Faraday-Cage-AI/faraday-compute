<!--
    @component
    Whether a source copy may still be used: an alert when its permission blocks new use,
    otherwise a note. Lists up to three source traces that need review. Renders nothing
    without a status.
-->
<script lang="ts">
    import InfoIcon from "@lucide/svelte/icons/info";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        openTraceImpact,
        sourcePermissionTitle,
        tracesNeedingAttention,
        type SourceEligibility,
    } from "./source-permission.ts";

    let { status }: { status: SourceEligibility | null | undefined } = $props();

    const studio = useStudio();
    const affected = $derived(status ? tracesNeedingAttention(status) : []);
</script>

{#if status}
    <Alert.Root
        variant={status.usable ? "default" : "destructive"}
        role={status.usable ? "note" : "alert"}
        data-source-state={status.state}
    >
        {#if status.usable}
            <InfoIcon />
        {:else}
            <TriangleAlertIcon />
        {/if}
        <Alert.Title>{sourcePermissionTitle(status)}</Alert.Title>
        <Alert.Description class="flex flex-col items-start gap-1">
            <p>
                {status.usable &&
                status.reason?.startsWith("Independent import. ")
                    ? status.reason.slice("Independent import. ".length)
                    : status.reason}
            </p>
            {#if status.expires_at}
                <p class="text-xs text-muted-foreground">
                    Earliest source expiry: {timestamp(status.expires_at)}.
                    Checked again before new use.
                </p>
            {/if}
            {#if affected.length}
                <div class="flex flex-wrap gap-1">
                    {#each affected.slice(0, 3) as trace (trace.id)}
                        <Button
                            variant="link"
                            size="sm"
                            class="h-auto px-0"
                            onclick={() => openTraceImpact(studio, trace.id)}
                        >
                            Review source trace
                        </Button>
                    {/each}
                </div>
            {/if}
            {#if affected.length > 3}
                <p class="text-xs text-muted-foreground">
                    {affected.length} source traces need attention.
                </p>
            {/if}
        </Alert.Description>
    </Alert.Root>
{/if}
