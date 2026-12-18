<script lang="ts">
    import ArrowRightIcon from "@lucide/svelte/icons/arrow-right";
    import UploadIcon from "@lucide/svelte/icons/upload";
    import PasteIcon from "@lucide/svelte/icons/clipboard-paste";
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

    let {
        upload,
        choose,
        paste,
    }: { upload: () => void; paste: () => void; choose: (file: File) => void } =
        $props();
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
    class="@container relative flex min-w-0 items-center justify-between gap-3 py-1 sm:py-2"
>
    <div class="flex min-w-0 flex-1 flex-col items-start gap-4">
        {#if pending}
            <h2
                class="font-serif text-[clamp(2.5rem,5.2cqw,3.8rem)] leading-[1.1] tracking-[-.045em]"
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
                class="max-w-full font-serif text-[clamp(2.5rem,5.2cqw,3.8rem)] leading-[1.1] tracking-[-.045em] wrap-anywhere"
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
                class="font-serif text-[clamp(2.5rem,5.2cqw,3.8rem)] leading-[1.1] tracking-[-.045em]"
            >
                Workspace activity
            </h2>
            <Button href={resolve("/(app)/evals")}>
                View evaluations <ArrowRightIcon data-icon="inline-end" />
            </Button>
        {:else}
            <div class="flex flex-col gap-2">
                <h2
                    class="font-serif text-[clamp(2.35rem,5.2cqw,3.8rem)] leading-[1.1] tracking-[-.045em] @max-[40rem]:pr-23 @max-[24rem]:pr-16"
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
            <div class="flex flex-wrap items-center gap-1 sm:gap-2">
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
                        "h-11 rounded-full px-5 text-[.98rem] has-data-[icon=inline-start]:pl-4 @max-[24rem]:px-3 @max-[24rem]:has-data-[icon=inline-start]:pl-3",
                        !prepared &&
                            !drafts &&
                            "bg-primary text-primary-foreground hover:bg-primary-hover",
                    ]}
                    data-quick="upload"
                    onclick={upload}
                >
                    <UploadIcon data-icon="inline-start" /> Upload and train
                </Button>
                <Button
                    data-quick="paste"
                    variant="ghost"
                    class="h-11 rounded-full text-[.97rem] text-foreground @max-[24rem]:px-2 @max-[24rem]:has-data-[icon=inline-start]:pl-2"
                    onclick={paste}
                >
                    <PasteIcon
                        data-icon="inline-start"
                        class="@max-[24rem]:hidden"
                    /> Paste rows
                </Button>
                {#if !prepared && !drafts}
                    <Button
                        variant="ghost"
                        class="h-11 rounded-full text-[.97rem] text-muted-foreground @max-[28rem]:w-10 @max-[28rem]:px-0"
                        title="New draft"
                        onclick={() => openNewLearningDraft(studio)}
                    >
                        <PlusIcon data-icon="inline-start" /><span
                            class="@max-[28rem]:sr-only"
                        >
                            New draft
                        </span>
                    </Button>
                {/if}
            </div>
        {/if}
    </div>

    <div
        class={[
            "shrink-0 basis-[32%] @min-[40rem]:block",
            viewer || pending || current
                ? "hidden"
                : "@max-[40rem]:absolute @max-[40rem]:top-0 @max-[40rem]:right-0 @max-[40rem]:w-22 @max-[24rem]:w-14",
        ]}
    >
        {#if viewer || pending || current}
            <FieldLines />
        {:else}
            <label
                title="Choose a training file"
                class="group relative block cursor-pointer rounded-2xl focus-within:ring-2 focus-within:ring-ring focus-within:ring-offset-4"
            >
                <FieldLines />
                <span
                    class="pointer-events-none absolute right-[8%] bottom-[7%] grid size-8 place-items-center rounded-full bg-background text-primary shadow-sm ring-1 ring-border transition-colors group-hover:bg-primary group-hover:text-primary-foreground @max-[40rem]:hidden"
                >
                    <PlusIcon class="size-4" />
                </span>
                <input
                    type="file"
                    data-quick="picker"
                    aria-label="Choose a training file"
                    accept=".csv,.tsv,.json,.jsonl,.ndjson"
                    class="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                    onchange={(event) => {
                        const file = event.currentTarget.files?.[0];
                        event.currentTarget.value = "";
                        if (file) choose(file);
                    }}
                />
            </label>
        {/if}
    </div>
</section>
