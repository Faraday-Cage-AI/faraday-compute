<!--
    @component
    A release check: whether the evaluation results and live readiness make the model
    eligible, and why not. Checking never changes production traffic.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { releaseCheckQuery } from "./logic.ts";
    import { readReleaseCheck, releaseCheckResults } from "./release-check.ts";
    import type { ReleaseCheck } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;

    let result = $state<ReleaseCheck | null>(null);
    let failure = $state("");

    onMount(() => {
        const params = detail.params ?? {};
        const saved = releaseCheckResults(studio);
        if (saved.result && saved.query === releaseCheckQuery(params)) {
            result = saved.result;
            return;
        }
        void load(params);
    });

    async function load(params: Record<string, string>) {
        const generation = studio.viewGeneration;
        try {
            const loaded = await readReleaseCheck(studio, params);
            if (
                studio.epoch !== epoch ||
                studio.viewGeneration !== generation ||
                studio.detail?.key !== detail.key
            )
                return;
            result = loaded;
        } catch (error) {
            if (studio.epoch === epoch && studio.detail?.key === detail.key)
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }
</script>

{#if failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>The release check could not be read.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else if !result}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-5 w-20" />
        <Skeleton class="h-16 w-full" />
    </div>
{:else}
    {@const r = result}
    <div class="flex flex-col gap-3">
        <div>
            <StatusBadge status={r.eligible ? "passed" : "blocked"} />
        </div>
        <KeyValues
            entries={[
                [
                    "Score",
                    r.score === undefined || r.score === null
                        ? ""
                        : String(r.score),
                ],
                ["Production changed", r.production_changed ? "Yes" : "No"],
            ]}
        />
        {#if r.reasons?.length}
            <ul class="list-disc pl-5 text-sm text-muted-foreground">
                {#each r.reasons as reason, index (index)}
                    <li>{reason}</li>
                {/each}
            </ul>
        {:else}
            <p class="text-sm text-muted-foreground">
                The configured eligibility checks passed.
            </p>
        {/if}
        <RawDetails value={r} />
    </div>
{/if}
