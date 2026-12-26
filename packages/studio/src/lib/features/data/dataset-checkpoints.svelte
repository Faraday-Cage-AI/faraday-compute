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

    function recheckScore(model: TrainedModel) {
        const score = model.recheck_score;
        const run = recoveredGrade(model);
        if (
            !run ||
            !score ||
            score.run_id !== run ||
            !Number.isSafeInteger(score.max_tokens) ||
            score.max_tokens < 1 ||
            score.max_tokens > 8192 ||
            !validGrade(score)
        )
            return null;
        return score;
    }

    const differentLimits = $derived(
        new Set(
            result?.choices
                .map((m) => recheckScore(m)?.max_tokens)
                .filter(Boolean),
        ).size > 1,
    );

    function validGrade(e: NonNullable<TrainedModel["evaluation"]>) {
        return (
            typeof e.gate_passed === "boolean" &&
            Number.isSafeInteger(e.total) &&
            Number.isSafeInteger(e.passed) &&
            e.total > 0 &&
            e.passed >= 0 &&
            e.passed <= e.total
        );
    }

    function grade(e: TrainedModel["evaluation"]) {
        if (!e) return "Not evaluated";
        if (!validGrade(e)) return "Score unavailable";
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
            {@const score = recheckScore(model)}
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
                {#if score}
                    <div class="tabular-nums">
                        <p>Recheck · {grade(score)}</p>
                        <p class="text-xs text-muted-foreground">
                            {score.max_tokens} output tokens max
                        </p>
                    </div>
                {:else}
                    <span class="tabular-nums">
                        {recheck
                            ? "Recheck available"
                            : grade(model.evaluation)}
                    </span>
                {/if}
                <div class="flex flex-wrap gap-1">
                    {#if recheck}
                        <Button
                            size="sm"
                            variant="link"
                            onclick={() =>
                                openManagedRun(studio, { id: recheck })}
                        >
                            View recheck
                        </Button>
                    {/if}
                    <Button
                        size="sm"
                        variant="link"
                        onclick={() => openManagedRun(studio, { id: model.id })}
                    >
                        View run
                    </Button>
                </div>
            </div>
        {/each}
        {#if result.errors}
            <p role="status">
                Some checkpoints couldn’t be verified. Refresh results to try
                again.
            </p>
        {/if}
        <p class="text-xs text-muted-foreground">
            {#if differentLimits}
                Output limits differ. Match test settings before comparing these
                scores.
            {:else}
                Compare checkpoints to verify test settings. Rechecks are
                separate from the original evaluation.
            {/if}
        </p>
    </section>
{:else}
    <p class="text-sm text-muted-foreground">
        No language model checkpoints available for this dataset version.
    </p>
{/if}
