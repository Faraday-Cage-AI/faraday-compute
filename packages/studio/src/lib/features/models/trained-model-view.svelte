<!--
    @component
    A trained model's detail: its evaluation and inference status, what can be done with
    the saved weights, its training facts and identity. "Try model" rereads the model
    before opening Inference and sends no prompt; "Start inference" asks for a cost estimate
    first. The serving lease shows only while the model serves.
-->
<script lang="ts">
    import ShareAccess from "./share-access.svelte";
    import { onMount } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValue from "#lib/components/studio/key-value.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import {
        loadManagedFiles,
        type ManagedFiles,
    } from "#lib/features/training/files.ts";
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import { supportsSavedServing } from "#lib/features/training/customer-compute.ts";
    import { recipeLabel } from "#lib/features/training/managed.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { openSavedServing } from "#lib/features/training/serving.ts";
    import {
        labelStatus,
        timestamp,
        type DateInput,
    } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import {
        canCheckPrivateExport,
        canRetryCapacity,
        canReuseExport,
    } from "./status.ts";
    import { modelName, creationTime } from "./identity.ts";
    import { validateInventoryModel } from "./inventory.ts";
    import { openModelComparison } from "./comparison.ts";
    import FromWeights from "./from-weights.svelte";
    import Recheck from "./recheck.svelte";
    import ModelBadge from "./model-badge.svelte";
    import AdapterExport from "./adapter-export.svelte";
    import { canExportAdapter } from "./adapter.ts";
    import ModelFiles from "#lib/features/training/managed-run-files.svelte";
    import {
        canServeTrainedModel,
        openTrainedModel,
        trainedModelLease,
        trainedModelReady,
        tryOwnedModel,
    } from "./open.ts";
    import {
        modelEvaluationLabel,
        modelSessionStatus,
        recoveredGrade,
    } from "./session.ts";
    import type { TrainedModel } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;

    let model = $state<TrainedModel | null>(null);
    let failure = $state("");
    let newRun = $state(false);
    let exporting = $state(false);
    let files = $state<ManagedFiles | null>(null);

    const id = $derived(detail.params?.id ?? "");
    const catalog = $derived(studio.managed.catalog);

    const checkpoint = $derived.by(() => {
        const profile = catalog?.compute?.profile_sha256;
        if (
            !model ||
            model.id !== id ||
            model.kind !== "causal-lm" ||
            (model.phase !== "stopped" && model.phase !== "serving") ||
            !model.access.allowed ||
            model.serving_from ||
            model.evaluation?.gate_passed !== true ||
            !studio.connected ||
            studio.epoch !== epoch ||
            studio.managed.error ||
            studio.workspace?.private_mcp_directory ||
            !supportsSavedServing(catalog) ||
            (catalog?.customer_compute &&
                catalog.customer_compute.workspace !== studio.workspaceId) ||
            !profile ||
            !/^[0-9a-f]{64}$/.test(profile) ||
            !model.artifact_sha256 ||
            !/^[0-9a-f]{64}$/.test(model.artifact_sha256)
        )
            return undefined;
        return { id, profile, artifact: model.artifact_sha256 };
    });

    /** Whether this view's record is still the one on screen. */
    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    const message = (error: unknown) =>
        error instanceof Error ? error.message : String(error);

    onMount(async () => {
        try {
            const record = validateInventoryModel(
                await studio.api(
                    `/v1/trained-models/${encodeURIComponent(id)}`,
                ),
            );
            if (!current()) return;
            if (record.id !== id)
                throw new Error("Model changed. Reopen the saved model.");
            model = record;
            studio.retitleDetail(
                detail.key,
                modelName(record),
                record.base_model || "Trained model",
            );
        } catch (error) {
            if (current()) failure = message(error);
        }
    });

    async function showFiles(runId: string) {
        const loaded = await loadManagedFiles(studio, runId);
        if (current()) files = loaded;
    }
</script>

{#if failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This model could not be loaded.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else if !model}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-5 w-32" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const m = model}
    {@const evaluation = modelEvaluationLabel(m)}
    {@const grade = recoveredGrade(m)}
    {@const status = modelSessionStatus(m, catalog)}
    {@const session = m.serving_session || m.serving.session_id}
    {@const ready = trainedModelReady(m)}
    {@const canServe = canServeTrainedModel(m, catalog)}
    {@const privateCheck = canCheckPrivateExport(m, catalog)}
    {@const canTrain =
        canReuseExport(m, catalog) &&
        catalog?.start_from_weights &&
        m.method === "sft" &&
        m.source.kind === "datasets" &&
        m.source.id &&
        m.evaluation?.dataset_sha256 &&
        m.artifact_sha256 &&
        m.model_sha256}
    <div class="flex flex-col gap-4">
        <div class="flex flex-wrap items-center gap-2">
            {#if evaluation.tone !== null}
                <ModelBadge label={evaluation.label} tone={evaluation.tone} />
            {:else}
                <span class="text-sm text-muted-foreground">
                    {grade ? "Recheck saved" : evaluation.label}
                </span>
            {/if}
            <ModelBadge label={status.label} tone={status.tone} />
            {#if status.detail}
                <small class="text-xs text-muted-foreground">
                    {status.detail}
                </small>
            {/if}
        </div>
        <div class="flex flex-wrap gap-2">
            {#if ready}
                <ActionButton action={() => tryOwnedModel(studio, m.id)}>
                    Try model
                </ActionButton>
            {/if}
            {#if session}
                <Button
                    variant={ready ? "outline" : "default"}
                    onclick={() => openManagedRun(studio, { id: session })}
                >
                    View session
                </Button>
            {:else if grade}
                <Button onclick={() => openManagedRun(studio, { id: grade })}>
                    View evaluation result
                </Button>
            {:else if canRetryCapacity(m, catalog)}
                <ActionButton action={() => openSavedServing(studio, m)}>
                    Retry with saved weights
                </ActionButton>
            {:else if canServe}
                <ActionButton action={() => openSavedServing(studio, m)}>
                    Start inference
                </ActionButton>
            {/if}
            <ActionButton
                variant={canServe ||
                ready ||
                session ||
                privateCheck ||
                grade ||
                !m.access.allowed
                    ? "outline"
                    : "default"}
                disabled={!m.access.allowed}
                action={() => showFiles(m.id)}
            >
                Model files
            </ActionButton>
            {#if checkpoint}
                {#key checkpoint.profile}
                    <McpLauncher goal="infer" {checkpoint} />
                {/key}
            {/if}
            {#if canExportAdapter(m)}
                <Button
                    variant="outline"
                    aria-expanded={exporting}
                    onclick={() => {
                        exporting = !exporting;
                    }}
                >
                    {exporting ? "Hide LoRA export" : "Export LoRA"}
                </Button>
            {/if}
            {#if m.kind === "causal-lm" && m.access.allowed && !m.serving_from}
                <Button
                    variant="outline"
                    onclick={() => openModelComparison(studio, m.id)}
                >
                    Compare
                </Button>
            {/if}
            {#if canTrain}
                <Button
                    variant="outline"
                    aria-expanded={newRun}
                    disabled={!!studio.managed.pending}
                    onclick={() => (newRun = !newRun)}
                >
                    Start from weights
                </Button>
            {/if}
            <Button
                variant="outline"
                onclick={() => openManagedRun(studio, { id: m.id })}
            >
                View training run
            </Button>
        </div>
        {#if privateCheck}
            <Recheck
                model={m}
                scored={false}
                reviewOnOpen={detail.params?.section === "evaluation-cost"}
            />
        {/if}
        {#if studio.workspaceId === "home" && studio.session && studio.workspace?.workspace_role === "admin" && m.kind === "causal-lm" && !m.serving_from}
            {#key m.id}
                <ShareAccess model={m} {current} />
            {/key}
        {/if}
        {#if exporting && canExportAdapter(m)}
            <AdapterExport model={m} {current} />
        {/if}
        {#if canServe && catalog?.execution === "kubernetes" && catalog.evaluation_only?.checkpoint && m.evaluation?.dataset_sha256}
            <Recheck model={m} scored={true} />
        {/if}
        {#if newRun && canTrain}
            <FromWeights model={m} close={() => (newRun = false)} />
        {/if}
        {#if m.weights_from && m.access.allowed}
            {@const parent = m.weights_from.run_id}
            <Button
                variant="link"
                class="self-start justify-self-start px-0"
                onclick={() => openTrainedModel(studio, { id: parent })}
            >
                Started from checkpoint {parent.slice(0, 8)}
            </Button>
        {/if}
        {#if !m.access.allowed}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Title>Source access is blocked.</Alert.Title>
                {#if m.access.detail}
                    <Alert.Description>{m.access.detail}</Alert.Description>
                {/if}
            </Alert.Root>
        {/if}
        <KeyValues>
            {#if creationTime(m.created_at)}
                <KeyValue label="Created" value={creationTime(m.created_at)} />
            {/if}
            <KeyValue label="Method" value={recipeLabel(m.method)} />
            <KeyValue
                label="Data"
                value="{m.source.name ?? ''} · {labelStatus(
                    m.source.evidence_kind,
                )}"
            />
            <KeyValue
                label="Training"
                value={m.training?.steps
                    ? `${m.training.steps} steps`
                    : "Unrecorded"}
            />
            {#if ready && m.serving.expires_at}
                <KeyValue label="Serving lease" value={trainedModelLease(m)} />
            {/if}
        </KeyValues>
        {#if files}
            {#key files}<ModelFiles {files} />{/key}
        {/if}
        <Collapsible.Root>
            <Collapsible.Trigger
                class={cn(
                    buttonVariants({ variant: "ghost", size: "sm" }),
                    "group/identity -ml-2.5",
                )}
            >
                <ChevronRightIcon
                    data-icon="inline-start"
                    class="transition-transform group-data-[state=open]/identity:rotate-90"
                />
                Model identity
            </Collapsible.Trigger>
            <Collapsible.Content class="flex flex-col gap-2 pt-2">
                <KeyValues>
                    <KeyValue label="Run">
                        <code class="font-mono text-xs break-all">{m.id}</code>
                    </KeyValue>
                    <KeyValue label="Weights SHA-256">
                        <code class="font-mono text-xs break-all">
                            {m.model_sha256 ?? ""}
                        </code>
                    </KeyValue>
                    <KeyValue label="Manifest SHA-256">
                        <code class="font-mono text-xs break-all">
                            {m.artifact_sha256 ?? ""}
                        </code>
                    </KeyValue>
                </KeyValues>
                <p class="text-xs text-muted-foreground">
                    Source approval checked {timestamp(
                        m.checked_at as DateInput,
                    )}. Model files are verified when opened.
                </p>
            </Collapsible.Content>
        </Collapsible.Root>
    </div>
{/if}
