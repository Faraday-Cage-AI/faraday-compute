<script lang="ts">
    import { onMount } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        openDatasetCheckpoints,
        readChoices,
    } from "../models/comparison.ts";
    import { modelChoice } from "../models/identity.ts";
    import { modelMethodLabel, recoveredGrade } from "../models/session.ts";
    import type { TrainedModel } from "../models/types.ts";
    import { openManagedRun } from "../training/open.ts";

    let { dataset }: { dataset: string } = $props();
    const studio = useStudio();
    const epoch = studio.epoch;
    let alive = true;
    let result = $state.raw<Awaited<ReturnType<typeof readChoices>>>();
    let failed = $state(false);
    const current = () => alive && studio.connected && studio.epoch === epoch;

    async function load() {
        if (!current()) return;
        failed = false;
        const id = dataset;
        try {
            const page = await readChoices(
                studio,
                null,
                { query: "", filters: { dataset_id: id } },
                4,
            );
            if (!current() || id !== dataset) return;
            if (
                new Set(page.choices.map((m) => m.id)).size !==
                page.choices.length
            )
                throw new Error("Duplicate checkpoint");
            result = page;
        } catch {
            if (current() && id === dataset) failed = true;
        }
    }

    onMount(() => {
        void load();
        return () => {
            alive = false;
        };
    });

    function compare() {
        if (!result || !current()) return;
        // Pin the visible pair even if a third checkpoint finishes before the click.
        const [newest, older] = result.choices;
        const pair =
            result.choices.length === 2 && !result.cursor && !result.errors
                ? { id: older.id, candidate: newest.id }
                : undefined;
        openDatasetCheckpoints(studio, dataset, pair);
    }

    function grade(model: TrainedModel) {
        const e = model.evaluation;
        if (!e)
            return recoveredGrade(model)
                ? "Recheck available"
                : "Not evaluated";
        if (
            typeof e.gate_passed !== "boolean" ||
            !Number.isSafeInteger(e.total) ||
            !Number.isSafeInteger(e.passed) ||
            e.total < 1 ||
            e.passed < 0 ||
            e.passed > e.total
        )
            return "Score unavailable";
        return (
            e.passed +
            " / " +
            e.total +
            " · " +
            (e.gate_passed ? "Gate passed" : "Gate failed")
        );
    }
</script>

{#if failed}
    <div class="flex flex-wrap items-center gap-2 text-sm">
        <span role="status">Couldn’t load training scores.</span>
        <Button size="sm" variant="link" onclick={load}>
            Retry checkpoints
        </Button>
    </div>
{:else if !result}
    <span class="text-sm text-muted-foreground" role="status">
        Checking for saved checkpoints…
    </span>
{:else if result.choices.length || result.cursor || result.errors}
    <section
        aria-label="Training scores"
        class="grid min-w-0 gap-2 rounded-lg border p-3 text-sm"
    >
        <div class="flex flex-wrap items-center justify-between gap-2">
            <h4 class="font-medium">
                {result.cursor ? "Recent training scores" : "Training scores"}
            </h4>
            <Button size="sm" variant="outline" onclick={compare}>
                Compare checkpoints
            </Button>
        </div>
        {#each result.choices as model (model.id)}
            {@const recheck = recoveredGrade(model)}
            <div
                class="flex flex-wrap items-center gap-x-4 gap-y-1 border-t pt-2"
            >
                <div class="min-w-0 flex-1 basis-44">
                    <p class="font-medium wrap-anywhere">
                        {modelChoice(model)}
                    </p>
                    <p class="text-xs text-muted-foreground">
                        {model.method ? modelMethodLabel(model) + " · " : ""}
                        {model.created_at
                            ? timestamp(model.created_at) + " · "
                            : ""}
                        {model.id.slice(-8)}
                    </p>
                </div>
                <span class="tabular-nums">{grade(model)}</span>
                <Button
                    size="sm"
                    variant="link"
                    onclick={() =>
                        openManagedRun(studio, { id: recheck ?? model.id })}
                >
                    {recheck ? "View recheck" : "View run"}
                </Button>
            </div>
        {/each}
        {#if result.errors}
            <p role="status">
                Some checkpoints couldn’t be verified. Refresh results to try
                again.
            </p>
        {/if}
        <p class="text-xs text-muted-foreground">
            Held-out tests from training. Compare checkpoints to verify test
            settings or see rechecks.
        </p>
    </section>
{:else}
    <p class="text-sm text-muted-foreground">
        No language model checkpoints available for this dataset version.
    </p>
{/if}
