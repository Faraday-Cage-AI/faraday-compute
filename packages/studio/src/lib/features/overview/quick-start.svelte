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

    let { upload }: { upload: () => void } = $props();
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
    class="@container flex min-w-0 items-center justify-between gap-3 py-2 sm:py-4"
>
    <div class="flex min-w-0 flex-1 flex-col items-start gap-6">
        {#if pending}
            <h2
                class="text-[clamp(2.25rem,3.4vw,3.4rem)] leading-[1.07] font-semibold tracking-[-0.042em]"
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
                class="max-w-full text-[clamp(2.25rem,3.4vw,3.4rem)] leading-[1.07] font-semibold tracking-[-0.042em] wrap-anywhere"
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
                class="text-[clamp(2.25rem,3.4vw,3.4rem)] leading-[1.07] font-semibold tracking-[-0.042em]"
            >
                Workspace activity
            </h2>
            <Button href={resolve("/(app)/evals")}>
                View evaluations <ArrowRightIcon data-icon="inline-end" />
            </Button>
        {:else}
            <div class="flex flex-col gap-2">
                <h2
                    class="text-[clamp(2.25rem,3.4vw,3.4rem)] leading-[1.07] font-semibold tracking-[-0.042em]"
                >
                    {prepared
                        ? available
                            ? "Train a model"
                            : "Review a dataset"
                        : drafts
                          ? "Resume a draft"
                          : returning
                            ? "New training run"
                            : "Train a model"}
                </h2>
                <p
                    class="max-w-[30rem] text-[1.04rem] leading-relaxed text-muted-foreground"
                >
                    {prepared
                        ? available
                            ? "Choose a saved dataset."
                            : "Connect compute to start training."
                        : drafts
                          ? "Continue in Training or upload a file."
                          : "Drop a CSV, TSV, JSON or JSONL file here."}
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
                <Button
                    variant={prepared || drafts ? "outline" : "default"}
                    class={[
                        "h-11 rounded-full px-5 has-data-[icon=inline-start]:pl-4",
                        !prepared &&
                            !drafts &&
                            "bg-foreground text-background hover:bg-foreground/85",
                    ]}
                    data-quick="upload"
                    onclick={upload}
                >
                    <UploadIcon data-icon="inline-start" /> Upload and train
                </Button>
                {#if !prepared && !drafts}
                    <Button
                        variant="ghost"
                        class="h-11 rounded-full text-muted-foreground"
                        onclick={() => openNewLearningDraft(studio)}
                    >
                        <PlusIcon data-icon="inline-start" /> New draft
                    </Button>
                {/if}
            </div>
        {/if}
    </div>

    <div class="hidden shrink-0 basis-[42%] @min-[40rem]:block">
        <FieldLines />
    </div>
</section>
