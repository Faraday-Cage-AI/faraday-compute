<!--
    @component
    Whether the comparison worker can take another run, in the compact form a preview
    shows. Without a connection it says when availability will load.
-->
<script lang="ts">
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { workerCard } from "./messages.ts";
    import type { ComparisonWorker } from "./types.ts";

    let { worker }: { worker: ComparisonWorker | null | undefined } = $props();

    const studio = useStudio();
    const card = $derived(workerCard(worker));
</script>

{#if !studio.workspace && (studio.checkingSession || studio.connectionIssue)}
    <p class="text-sm text-muted-foreground">
        Comparison status will load when the workspace reconnects.
    </p>
{:else if !studio.connected}
    <p class="text-sm text-muted-foreground">
        Connect to see comparison availability.
    </p>
{:else}
    <section
        aria-label="Comparison availability"
        data-worker-state={card.state}
        class={cn(
            "flex flex-col gap-1 rounded-lg border p-3 text-sm",
            card.state === "unavailable" &&
                "border-destructive/40 bg-destructive/5",
        )}
    >
        <strong class="font-medium">{card.title}</strong>
        <p>{card.detail}</p>
        <small class="text-xs text-muted-foreground">
            Checked {worker?.checked_at
                ? timestamp(worker.checked_at)
                : "status unavailable"}. One comparison runs at a time.
            Availability can change.
        </small>
    </section>
{/if}
