<script lang="ts">
    import ArrowRightIcon from "@lucide/svelte/icons/arrow-right";
    import UploadIcon from "@lucide/svelte/icons/upload";
    import FieldLines from "./field-lines.svelte";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import { resolve } from "$app/paths";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { managedModelOptions } from "#lib/features/training/run-request.ts";
    import {
        openNewLearningDraft,
        openManagedRun,
    } from "#lib/features/training/open.ts";
    import {
        managedActive,
        managedMethodLabel,
    } from "#lib/features/training/managed.ts";
    import ManagedStatusBadge from "#lib/features/training/managed-status-badge.svelte";
    import {
        openManagedRunForm,
        runFormDatasets,
    } from "#lib/features/training/run-form.ts";
    import ActionButton from "#lib/components/studio/action-button.svelte";

    import { stockRecipe } from "../data/synthetic.ts";
    let {
        upload,
        sample,
    }: { upload: () => void; sample?: () => Promise<void> } = $props();
    const studio = useStudio();
    const current = $derived(
        studio.managed.error
            ? undefined
            : studio.managed.items.find(managedActive),
    );
    const drafts = $derived(studio.trainingDrafts.items.length);
    const catalog = $derived(studio.managed.catalog);
    const prepared = $derived(
        catalog ? runFormDatasets(studio, catalog).length : 0,
    );
    const available = $derived(
        catalog?.available &&
            !studio.managed.error &&
            managedModelOptions(catalog).length > 0,
    );
    const viewer = $derived(studio.workspace?.workspace_role === "viewer");
    const pending = $derived(studio.managed.pending);
    const returning = $derived(
        !!(
            pending ||
            current ||
            prepared ||
            drafts ||
            studio.managed.items.length ||
            studio.trainingRecords?.items.length ||
            studio.endpoints.length
        ),
    );
</script>

<section
    aria-label="Next step"
    class="@container flex min-w-0 items-center justify-between gap-3"
>
    <div class="flex min-w-0 flex-1 flex-col items-start gap-4">
        {#if pending}
            <h2
                class="font-serif text-[clamp(2.1rem,3.2vw,3rem)] leading-[1.08] tracking-[-0.035em]"
            >
                Check your last submission
            </h2>
            <p class="text-sm text-muted-foreground">
                Resolve its status before submitting another run.
            </p>
            <Button href={resolve("/(app)/training")}>
                Review submission <ArrowRightIcon data-icon="inline-end" />
            </Button>
        {:else if current}
            {@const run = current}
            <div
                class="flex flex-wrap items-center gap-2 text-xs font-medium text-muted-foreground"
            >
                <ManagedStatusBadge {run} />
                {managedMethodLabel(run)}
            </div>
            <h2
                class="max-w-full font-serif text-[clamp(2.1rem,3.2vw,3rem)] leading-[1.08] tracking-[-0.035em] wrap-anywhere"
            >
                {run.request?.name || run.id}
            </h2>
            <p class="max-w-full text-sm wrap-anywhere text-muted-foreground">
                Base model · {run.request?.model ?? "Unknown"}
                {run.request?.instance_type
                    ? "· " + run.request.instance_type
                    : ""}
            </p>
            <Button onclick={() => openManagedRun(studio, run)}>
                View run <ArrowRightIcon data-icon="inline-end" />
            </Button>
        {:else if viewer}
            <h2
                class="font-serif text-[clamp(2.1rem,3.2vw,3rem)] leading-[1.08] tracking-[-0.035em]"
            >
                Workspace activity
            </h2>
            <Button href={resolve("/(app)/evals")}>
                View evaluations <ArrowRightIcon data-icon="inline-end" />
            </Button>
        {:else}
            <div class="flex flex-col gap-2">
                <h2
                    class="font-serif text-[clamp(2.1rem,3.2vw,3rem)] leading-[1.08] tracking-[-0.035em]"
                >
                    {prepared
                        ? available
                            ? "Train with a saved dataset"
                            : "Your dataset is ready for review"
                        : drafts
                          ? "Finish training setup"
                          : returning
                            ? "Start a new run"
                            : "Train your first model"}
                </h2>
                <p
                    class="max-w-[33rem] text-base leading-relaxed text-muted-foreground"
                >
                    {prepared
                        ? available
                            ? "Check the data split, choose a model and review the cost before training."
                            : "You can prepare a draft now. Connect compute before starting a managed run."
                        : drafts
                          ? "Open a draft in Training or start with a new file."
                          : sample
                            ? "Try a stock decision on the workspace CPU or upload your own examples. No GPU setup required."
                            : "Drop a CSV, TSV, JSON or JSONL file here. Review your examples before saving."}
                </p>
            </div>
            <div class="flex flex-wrap items-center gap-2">
                {#if prepared && available}
                    <ActionButton action={() => openManagedRunForm(studio)}>
                        <PlusIcon data-icon="inline-start" /> New run
                    </ActionButton>
                {:else if prepared || drafts}
                    <Button href={resolve("/(app)/training")}>
                        Open training <ArrowRightIcon data-icon="inline-end" />
                    </Button>
                {/if}
                {#if sample}
                    <ActionButton data-quick="sample" action={sample}>
                        Try {stockRecipe.count} examples <ArrowRightIcon
                            data-icon="inline-end"
                        />
                    </ActionButton>
                {/if}
                <Button
                    variant={prepared || drafts || sample
                        ? "outline"
                        : "default"}
                    data-quick="upload"
                    onclick={upload}
                >
                    <UploadIcon data-icon="inline-start" /> Upload and train
                </Button>
                {#if !prepared && !drafts}
                    <Button
                        variant="ghost"
                        onclick={() => openNewLearningDraft(studio)}
                    >
                        New draft
                    </Button>
                {/if}
            </div>
        {/if}
    </div>

    <div class="hidden shrink-0 basis-[31%] @min-[38rem]:block">
        <FieldLines />
    </div>
</section>
