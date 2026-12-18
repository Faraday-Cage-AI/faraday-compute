<!--
    @component
    How each endpoint's comparison requests are recorded in the trace inbox.
-->
<script lang="ts">
    import { useStudio } from "#lib/state/context.ts";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { captureSummary } from "./messages.ts";
    import type { ComparisonPlan } from "./types.ts";

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    let { plan }: { plan: ComparisonPlan } = $props();
</script>

{#if !plan.capture_contracts}
    <p class="text-xs text-muted-foreground">
        Trace recording settings were not saved in this older report.
    </p>
{:else}
    <section aria-label="Trace recording" class="flex flex-col gap-2 text-sm">
        <h3 class="font-medium">Trace recording</h3>
        {#each Object.entries(plan.capture_contracts) as [name, capture] (name)}
            <div
                class="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-2"
            >
                <div class="flex flex-col gap-0.5">
                    <strong class="font-medium" title={name}>
                        {modelLabel(name)}
                    </strong>
                    <small class="text-xs text-muted-foreground">
                        {captureSummary(capture)}
                    </small>
                </div>
                <Badge variant="secondary">Evaluation evidence</Badge>
            </div>
        {/each}
        <p class="text-xs text-muted-foreground">
            Captured comparison requests stay out of training approval and
            managed exports. Capture is best-effort; reports can link only to
            records that reached the inbox. This does not change provider
            logging or its retention.
        </p>
    </section>
{/if}
