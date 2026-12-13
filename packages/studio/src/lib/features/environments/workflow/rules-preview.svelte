<!--
    @component
    The evaluation rules a comparison preview will apply. Rendered inside the preview.
    Shows nothing unless the preview is a final test; a used test offers only its saved
    rules, an unused one offers to set criteria before the run.
-->
<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { openWorkflowRules } from "../open.ts";
    import type { BenchmarkPlan } from "../types.ts";
    import {
        downloadWorkflowRules,
        freezeWorkflowCriteria,
    } from "./actions.ts";
    import { previewRule, ruleThresholds } from "./results.ts";

    let { plan }: { plan: BenchmarkPlan } = $props();

    const studio = useStudio();
    const environmentId = $derived(plan.environment_id ?? "");
    const rule = $derived(previewRule(plan));
</script>

{#if plan.spec?.split === "test"}
    <section class="flex flex-col items-start gap-2">
        {#if plan.test_used}
            <h3 class="text-sm font-medium">Final test already used</h3>
            <p class="text-xs text-muted-foreground">
                Open the saved report. Use development tasks for another
                comparison.
            </p>
            <Button
                variant="outline"
                size="sm"
                onclick={() => openWorkflowRules(studio, environmentId)}
            >
                Saved rules
            </Button>
        {:else}
            <h3 class="text-sm font-medium">Final-test criteria</h3>
            {#if rule}
                {@const r = rule}
                <p class="text-sm">{r.name} · Frozen before this test</p>
                <p class="text-xs text-muted-foreground">
                    {ruleThresholds(r)}
                </p>
                <ActionButton
                    variant="ghost"
                    size="sm"
                    action={() => downloadWorkflowRules(studio, r.id)}
                >
                    Download criteria
                </ActionButton>
            {:else}
                <p class="text-xs text-muted-foreground">
                    Set the quality, latency and cost thresholds before running
                    the final test.
                </p>
                <div class="flex flex-wrap gap-2">
                    <ActionButton
                        variant="outline"
                        size="sm"
                        action={() => freezeWorkflowCriteria(studio)}
                    >
                        Set criteria
                    </ActionButton>
                    <Button
                        variant="ghost"
                        size="sm"
                        onclick={() => openWorkflowRules(studio, environmentId)}
                    >
                        Saved rules
                    </Button>
                </div>
            {/if}
        {/if}
    </section>
{/if}
