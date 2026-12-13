<!--
    @component
    Whether a trace links to other work in the same request, with the way to follow it or
    to connect services.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { openTraceLinkedGuide } from "../guides/index.ts";
    import { openTraceRelated } from "../open.ts";
    import type { TraceDetail } from "./types.ts";

    let { record }: { record: TraceDetail } = $props();

    const studio = useStudio();
    const context = $derived(record.body.context);
</script>

<section
    class="flex flex-col gap-3 rounded-md border p-3 sm:flex-row sm:items-center"
>
    <div class="flex min-w-0 flex-1 flex-col gap-1">
        <span
            class="text-xs font-medium tracking-wide text-muted-foreground uppercase"
        >
            Across services
        </span>
        <h3 class="text-sm font-medium">
            {context
                ? "Follow this request"
                : "Keep the next request connected"}
        </h3>
        <p class="text-sm text-muted-foreground">
            {context
                ? "See the work linked to this step, then open each capture."
                : "This capture has no parent information. Add context to follow new requests across your services."}
        </p>
        {#if context}
            <code class="font-mono text-xs break-all">{context.trace_id}</code>
        {/if}
    </div>
    {#if context}
        <Button
            variant="outline"
            onclick={() => openTraceRelated(studio, record.id)}
        >
            View related work
        </Button>
    {:else}
        <Button variant="outline" onclick={() => openTraceLinkedGuide(studio)}>
            Connect services
        </Button>
    {/if}
</section>
