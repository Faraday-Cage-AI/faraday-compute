<script lang="ts">
    import { onDestroy, untrack } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { trainingMethod } from "./methods.ts";
    import { openNewLearningDraft } from "./open.ts";
    import {
        acceptsDataset,
        draftMethodName,
        preparedSources,
        type DraftRecord,
        type DraftTarget,
    } from "./drafts.ts";

    let {
        datasetId,
        target,
        disabled = false,
        onopen,
    }: {
        datasetId: string;
        target?: DraftTarget;
        disabled?: boolean;
        onopen?: () => void;
    } = $props();

    const studio = useStudio();
    const epoch = untrack(() => studio.epoch);
    const active = $derived(
        studio.connected &&
            studio.epoch === epoch &&
            studio.workspace?.workspace_role !== "viewer",
    );
    const dataset = $derived(
        preparedSources(studio).find(
            (s) => s.kind === "datasets" && s.id === datasetId,
        ),
    );
    const eligible = $derived.by(() => {
        const source = dataset;
        if (!active || !source) return [];
        return (studio.trainingDrafts.items as unknown as DraftRecord[]).filter(
            (d) => d.spec && acceptsDataset(d, source),
        );
    });
    let selection = $state("");
    const selected = $derived(
        target ?? eligible.find((d) => d.digest === selection),
    );
    let destroyed = false;
    onDestroy(() => {
        destroyed = true;
    });

    async function review() {
        const chosen = selected;
        const source = dataset;
        if (!active || !chosen || !source || disabled) return;
        const view = studio.viewGeneration;
        const draft = await studio.api<DraftRecord>(
            `/v1/training-drafts/${encodeURIComponent(chosen.id)}`,
        );
        if (
            destroyed ||
            !active ||
            disabled ||
            view !== studio.viewGeneration ||
            dataset?.id !== source.id ||
            selected?.digest !== chosen.digest
        )
            return;
        if (
            draft.id !== chosen.id ||
            draft.digest !== chosen.digest ||
            !acceptsDataset(draft, dataset)
        )
            throw new Error(
                "This draft changed or needs different data. Reopen it in Training to review the latest choices.",
            );
        if (
            openNewLearningDraft(studio, {
                previous: draft,
                attachDataset: source.id,
            })
        )
            onopen?.();
    }
</script>

{#if active && !target && dataset && studio.trainingDrafts.truncated}
    <p class="my-2 text-sm text-muted-foreground">
        Matches cover the latest 200 drafts. Open older drafts by ID with the
        CLI.
    </p>
{/if}
{#if active && (target || eligible.length)}
    <div class="my-3 flex min-w-0 flex-wrap items-end gap-2">
        {#if target}
            <p class="self-center text-sm font-medium wrap-anywhere">
                {target.name} · {draftMethodName(target.method)}
            </p>
        {:else}
            <label class="grid min-w-0 flex-1 gap-1 text-sm font-medium">
                Use a saved draft
                <select
                    class="h-9 w-full min-w-0 rounded-md border bg-background px-2 text-sm"
                    bind:value={selection}
                    {disabled}
                >
                    <option value="">Choose a draft without data</option>
                    {#each eligible as d (d.id)}
                        <option value={d.digest}>
                            {d.spec.name} · {draftMethodName(d.spec.method)} · {d
                                .spec.model_choice || "Choose model later"} · v{d.revision}
                            · {d.id.slice(0, 8)}
                        </option>
                    {/each}
                </select>
            </label>
        {/if}
        {#if target && (!dataset || !dataset.files[trainingMethod(target.method).file])}
            <p role="status" class="text-sm text-muted-foreground">
                {#if !dataset}
                    Refresh Data and open the saved dataset to continue.
                {:else}
                    This dataset doesn’t contain the examples required for {draftMethodName(
                        target.method,
                    )}. The draft is unchanged.
                {/if}
            </p>
        {:else}
            <ActionButton
                variant={target ? "default" : "outline"}
                disabled={disabled || !selected}
                action={review}
            >
                Review draft
            </ActionButton>
        {/if}
    </div>
{/if}
