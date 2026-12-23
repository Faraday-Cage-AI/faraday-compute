<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        compareEnvironment,
        showEnvironmentPreview,
    } from "../environments/comparisons/actions.ts";
    import { openEnvironment } from "../environments/open.ts";
    import type { EvalCheck } from "./eval-check.ts";

    let {
        report,
        disabled = false,
    }: { report: EvalCheck; disabled?: boolean } = $props();
    const studio = useStudio();
</script>

{#if report.environment_id}
    {@const id = report.environment_id}
    {@const plan = report.plan}
    <section
        class="my-3 flex flex-wrap items-center gap-2 rounded-lg border p-3 text-sm"
        aria-label="Saved benchmark"
    >
        <div class="mr-auto">
            <h3 class="font-medium">
                {plan ? "Benchmark ready for review" : "Environment saved"}
            </h3>
            <p class="text-xs text-muted-foreground">
                {#if plan}
                    {plan.spec?.models?.join(" vs ")} · {plan.unique_tasks_per_model}
                    development tasks · up to {plan.maximum_model_requests} calls
                {:else}
                    {report.counts.dev} development tasks · {report.counts.test} reserved
                    for final testing
                {/if}
            </p>
        </div>
        <Button
            variant="ghost"
            size="sm"
            {disabled}
            onclick={() => openEnvironment(studio, { id })}
        >
            Open environment
        </Button>
        <Button
            variant="outline"
            size="sm"
            {disabled}
            onclick={() =>
                compareEnvironment(studio, id, { blind_review: true })}
        >
            Compare replies blind
        </Button>
        {#if plan}
            <Button
                size="sm"
                {disabled}
                onclick={() => showEnvironmentPreview(studio, id, plan)}
            >
                Review benchmark
            </Button>
        {:else}
            <Button
                size="sm"
                {disabled}
                onclick={() =>
                    compareEnvironment(studio, id, {
                        protocol: "direct_answer",
                        split: "dev",
                    })}
            >
                Compare models
            </Button>
        {/if}
    </section>
{/if}
