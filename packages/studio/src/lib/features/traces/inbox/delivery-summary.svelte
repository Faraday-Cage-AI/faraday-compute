<!--
    @component
    Hosted inference capture: how many endpoints capture traces and this operator's
    delivery counters since it started.
-->
<script lang="ts">
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import Panel from "#lib/components/studio/panel.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();

    const configured = $derived(
        studio.endpoints.filter(
            (endpoint) =>
                (endpoint.config as { trace?: unknown } | undefined)?.trace,
        ).length,
    );
    const delivery = $derived(studio.traceDelivery);
    const count = (name: string) => Number(delivery?.[name] ?? 0);
</script>

<Panel title="Hosted inference capture">
    <div class="flex flex-col gap-2 text-sm">
        <p>
            {configured
                ? `${configured} endpoint${configured === 1 ? "" : "s"} configured for capture.`
                : "Enable metadata capture when adding an inference endpoint, or connect your application with the Python SDK."}
        </p>
        {#if delivery}
            <p class="text-xs text-muted-foreground">
                {count("delivered")} delivered · {count("pending")} pending · {count(
                    "failed",
                )} failed · {count("dropped")} dropped · {count(
                    "suppressed_content",
                )} content captures omitted. Counts cover this operator process since
                restart. External SDK queues report their own status.
            </p>
            {#if count("failed") || count("dropped") || count("suppressed_content")}
                <Alert.Root variant="destructive">
                    <TriangleAlertIcon />
                    <Alert.Title>
                        Some traces or content could not be saved. Application
                        requests continue independently. Check the capture
                        policy, storage and queue before relying on coverage.
                    </Alert.Title>
                </Alert.Root>
            {/if}
        {/if}
    </div>
</Panel>
