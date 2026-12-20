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
    const settings = $derived(Object.values(plan.regrade_capture ?? {}));
    const missing = $derived(
        settings.filter((s) => s !== "output_requested").length,
    );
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
                {#if plan.regrade_capture?.[name]}
                    <Badge variant="secondary">
                        {plan.regrade_capture[name] === "output_requested"
                            ? "Output requested"
                            : "Scores only"}
                    </Badge>
                {/if}
            </div>
        {/each}
        {#if missing}
            <p class="text-sm">
                {missing === settings.length
                    ? "Changing the grader will require a new run."
                    : "Models marked Scores only will need a new run if you change the grader."}
                To reuse answers, enable output capture with evaluation permission
                before starting.
            </p>
        {/if}
        <p class="text-xs text-muted-foreground">
            {#if settings.length > missing}Only saved, unredacted answers with
                current permission can be regraded.{/if}
            Comparison traces stay out of training and managed exports. Provider logging
            is unchanged.
        </p>
    </section>
{/if}
