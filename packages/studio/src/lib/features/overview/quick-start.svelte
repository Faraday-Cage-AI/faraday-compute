<script lang="ts">
    import ArrowRightIcon from "@lucide/svelte/icons/arrow-right";
    import UploadIcon from "@lucide/svelte/icons/upload";
    import BoxesIcon from "@lucide/svelte/icons/boxes";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import { resolve } from "$app/paths";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { artifactsOf } from "#lib/features/data/logic.ts";
    import { stockRecipe } from "#lib/features/data/synthetic.ts";
    import {
        openNewLearningDraft,
        openManagedRun,
    } from "#lib/features/training/open.ts";
    import {
        managedActive,
        managedMethodLabel,
    } from "#lib/features/training/managed.ts";
    import ManagedStatusBadge from "#lib/features/training/managed-status-badge.svelte";
    import { openManagedRunForm } from "#lib/features/training/run-form.ts";
    import ActionButton from "#lib/components/studio/action-button.svelte";

    let {
        upload,
        sample,
    }: { upload: () => void; sample: () => Promise<void> } = $props();
    const studio = useStudio();
    const current = $derived(
        studio.managed.error
            ? undefined
            : studio.managed.items.find(managedActive),
    );
    const prepared = $derived(artifactsOf(studio.workspace, "datasets").length);
    const drafts = $derived(studio.trainingDrafts.items.length);
    const catalog = $derived(studio.managed.catalog);
    const available = $derived(catalog?.available && !studio.managed.error);
    const enabled = $derived(studio.endpoints.filter((e) => e.enabled).length);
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
    class="grid min-w-0 overflow-hidden rounded-xl border bg-card lg:grid-cols-[minmax(0,1.4fr)_minmax(20rem,1fr)]"
>
    <div
        class="flex min-w-0 flex-col items-start justify-center gap-4 px-5 py-6 sm:p-7"
    >
        {#if pending}
            <h2 class="text-xl font-semibold tracking-tight">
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
                class="max-w-full text-xl font-semibold tracking-tight wrap-anywhere"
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
            <h2 class="text-xl font-semibold tracking-tight">
                Workspace activity
            </h2>
            <Button href={resolve("/(app)/evals")}>
                View evaluations <ArrowRightIcon data-icon="inline-end" />
            </Button>
        {:else}
            <div class="flex flex-col gap-2">
                <h2 class="text-2xl font-semibold tracking-tight">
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
                    class="max-w-md text-sm leading-relaxed text-muted-foreground"
                >
                    {prepared
                        ? available
                            ? "Check the data split, choose a model and review the cost before training."
                            : "You can prepare a draft now. Connect compute before starting a managed run."
                        : drafts
                          ? "Open a draft in Training or start with a new file."
                          : "Upload a CSV, JSON or JSONL file. Review the cleaned examples and set aside test cases before training."}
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
                    onclick={upload}
                >
                    <UploadIcon data-icon="inline-start" /> Upload and train
                </Button>
                {#if !prepared && !drafts}
                    <Button
                        variant="outline"
                        onclick={() => openNewLearningDraft(studio)}
                    >
                        New draft
                    </Button>
                {/if}
            </div>
        {/if}
    </div>
    {#if !returning && !viewer}
        <div
            class="flex min-w-0 flex-col justify-center gap-3 border-t bg-muted/60 px-5 py-5 sm:px-7 lg:border-t-0 lg:border-l"
        >
            <div class="flex items-center gap-2 text-sm font-medium">
                <BoxesIcon class="size-4 text-primary" /> Stock decisions
                <span class="ml-auto text-xs font-normal text-muted-foreground">
                    Synthetic
                </span>
            </div>
            <div class="rounded-lg border bg-background text-xs">
                <div
                    class="grid grid-cols-[1fr_auto] items-center gap-2 border-b px-3 py-2"
                >
                    <span>12 available · 8 requested</span><span
                        class="font-mono font-medium text-success"
                    >
                        ship
                    </span>
                </div>
                <div
                    class="grid grid-cols-[1fr_auto] items-center gap-2 px-3 py-2"
                >
                    <span>4 available · 6 requested</span><span
                        class="font-mono font-medium text-warning"
                    >
                        hold
                    </span>
                </div>
            </div>
            <div class="flex flex-wrap items-center gap-x-3 gap-y-1">
                <ActionButton action={sample} variant="link" class="h-auto p-0">
                    Try {stockRecipe.count} examples <ArrowRightIcon
                        data-icon="inline-end"
                    />
                </ActionButton>
                <span class="text-xs text-muted-foreground">No GPU needed</span>
            </div>
        </div>
    {:else}
        <div
            class="flex flex-col items-start justify-center gap-3 border-t bg-muted/60 px-5 py-5 sm:px-7 lg:border-t-0 lg:border-l"
        >
            <h3 class="text-sm font-semibold">
                {enabled ? "Try a model" : "Connect a model"}
            </h3>
            <p class="max-w-sm text-sm text-muted-foreground">
                {enabled
                    ? "Check endpoint access and pricing before sending a prompt."
                    : "Browse available models or add an endpoint to run inference."}
            </p>
            <div class="flex flex-wrap gap-2">
                <Button variant="outline" href={resolve("/(app)/inference")}>
                    Open inference
                </Button>
                {#if !viewer}
                    <ActionButton variant="ghost" action={sample}>
                        Try {stockRecipe.count} examples
                    </ActionButton>
                {/if}
            </div>
        </div>
    {/if}
</section>
