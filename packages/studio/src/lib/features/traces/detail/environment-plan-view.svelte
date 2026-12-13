<!--
    @component
    The workflow environment previewed from reviewed traces. A new preview replaces the
    shown one and starts over.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        currentTracePreview,
        planTraceEnvironment,
    } from "./environment-plan.ts";
    import EnvironmentPlanPreview from "./environment-plan-preview.svelte";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const preview = $derived(
        studio.detail?.key === detail.key ? currentTracePreview(studio) : null,
    );
</script>

{#if preview}
    {#key preview}
        <EnvironmentPlanPreview {preview} />
    {/key}
{:else}
    <div class="flex flex-col gap-3">
        <p class="text-sm">Preview the current examples before building.</p>
        <div>
            <Button onclick={() => planTraceEnvironment(studio)}>
                Build environment
            </Button>
        </div>
    </div>
{/if}
