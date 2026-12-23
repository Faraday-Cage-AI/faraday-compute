<!--
    @component
    A source snapshot or dataset: its counts, overlap checks and lineage, the verified
    files to download, its data permissions and the next steps that use it. A source
    whose permission blocks new use keeps its counts but disables downloads and the
    actions that use it.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import DownloadIcon from "@lucide/svelte/icons/download";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValue from "#lib/components/studio/key-value.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import SourcePermissionNote from "#lib/features/environments/source-permission-note.svelte";
    import TrainingVariants from "./training-variants.svelte";
    import LocalLora from "../training/local-lora.svelte";
    import DatasetComparison from "./dataset-comparison.svelte";
    import { benchmarkRestriction } from "./eval-check.ts";
    import DatasetHistory from "./dataset-history.svelte";
    import {
        sourceBlockedReason,
        sourceUseBlocked,
    } from "#lib/features/environments/source-permission.ts";
    import { openNewPlan } from "#lib/features/plans/new-plan.ts";
    import AttachDataset from "#lib/features/training/attach-dataset.svelte";
    import { openNewLearningDraft } from "#lib/features/training/open.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import {
        artifactFiles,
        downloadArtifactFile,
        loadArtifact,
    } from "./artifact.ts";
    import { openBuild } from "./forms.svelte.ts";
    import { metricLabel, splitCounts } from "./logic.ts";
    import { artifactLabel, artifactTitle, openArtifact } from "./open.ts";
    import UploadImpact from "./upload-impact.svelte";
    import PreviewTable from "./preview-table.svelte";
    import type { ArtifactManifest, SnapshotPreview } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const ref = $derived({
        kind: detail.params?.kind ?? "",
        id: detail.params?.id ?? "",
    });
    const isDataset = $derived(ref.kind === "datasets");

    let record = $state<ArtifactManifest | null>(null);
    let error = $state("");
    let preview = $state<SnapshotPreview | null>(null);
    let previewError = $state("");
    let reviewing = $state(false);
    let showingImpact = $state(false);
    let confirming = $state(false);
    let withdrawing = $state(false);
    let withdrawn = false;

    const blocked = $derived(sourceUseBlocked(record?.source_eligibility));
    const blockedTitle = $derived(blocked ? sourceBlockedReason : undefined);
    const policy = $derived(record?.policy ?? record?.source?.policy);
    const sources = $derived(
        record?.sources ?? (record?.source ? [record.source] : []),
    );
    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    const message = (reason: unknown) =>
        reason instanceof Error ? reason.message : String(reason);

    async function load() {
        const manifest = await loadArtifact(studio, ref);
        if (!current()) return;
        record = manifest;
        studio.selected = {
            type: "artifact",
            kind: ref.kind,
            id: ref.id,
            record: manifest,
        };
        studio.retitleDetail(
            detail.key,
            artifactTitle(manifest),
            artifactLabel(ref.kind),
        );
        if (
            ref.kind === "snapshots" &&
            !sourceUseBlocked(manifest.source_eligibility)
        )
            loadPreview();
    }

    async function loadPreview() {
        try {
            const result = await studio.api<SnapshotPreview>(
                `/v1/data/snapshots/${encodeURIComponent(ref.id)}/preview`,
            );
            if (current()) preview = result;
        } catch (reason) {
            if (current()) previewError = message(reason);
        }
    }

    async function verify() {
        const manifest = await loadArtifact(studio, ref);
        if (!current() || withdrawn) return;
        record = manifest;
        if (sourceUseBlocked(manifest.source_eligibility)) preview = null;
        studio.notify("Manifest and file hashes verified.");
    }

    async function withdraw(snapshot: string) {
        if (!record || !current() || !confirming || blocked || withdrawing)
            return;
        withdrawing = true;
        try {
            const result = await studio.post<
                Pick<ArtifactManifest, "id" | "source_eligibility">
            >("/v1/data/datasets/" + encodeURIComponent(ref.id) + "/withdraw", {
                snapshot_id: snapshot,
                confirm_withdrawal_and_stop: true,
            });
            if (!current()) return;
            if (
                result.id !== ref.id ||
                result.source_eligibility?.state !== "blocked"
            ) {
                throw new Error("Reopen the dataset to check its approval.");
            }
            withdrawn = true;
            showingImpact = true;
            confirming = false;
            reviewing = false;
            record = {
                ...record,
                source_eligibility: result.source_eligibility,
            };
            studio.selected = {
                type: "artifact",
                kind: ref.kind,
                id: ref.id,
                record,
            };
            studio.notify("Upload approval withdrawn.");
        } finally {
            withdrawing = false;
        }
    }

    async function download(filename: string) {
        if (!record) return;
        await downloadArtifactFile(studio, ref, record, filename, current);
    }

    onMount(() => {
        load().catch((reason: unknown) => {
            if (current()) error = message(reason);
        });
    });
</script>

{#if error}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This artifact could not be verified.</Alert.Title>
        <Alert.Description>{error}</Alert.Description>
    </Alert.Root>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-1/3" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const manifest = record}
    <div class="flex flex-col gap-5">
        <div>
            <StatusBadge
                status={manifest.evidence_kind ??
                    manifest.source?.evidence_kind}
            />
        </div>
        {#if manifest.training_variants}
            <p class="text-sm">
                {manifest.training_variants.added} synthetic training examples · {manifest
                    .training_variants.recipe}.
                <Button
                    variant="link"
                    size="sm"
                    class="h-auto p-0"
                    onclick={() =>
                        manifest.training_variants &&
                        openArtifact(studio, {
                            kind: "datasets",
                            id: manifest.training_variants.source_dataset,
                        })}
                >
                    Open original dataset
                </Button>
            </p>
        {/if}
        <SourcePermissionNote status={manifest.source_eligibility} />
        <KeyValues>
            <KeyValue label="Project" value={policy?.project} />
            {#if isDataset}
                <KeyValue
                    label="Train / dev / test"
                    value={splitCounts(manifest.counts)}
                />
                <KeyValue
                    label="Group overlap"
                    value={manifest.checks?.group_overlap}
                />
                <KeyValue
                    label="Prompt overlap"
                    value={manifest.checks?.normalized_prompt_overlap}
                />
                <KeyValue
                    label="Metric"
                    value={metricLabel(manifest.spec?.metric)}
                />
            {:else}
                <KeyValue label="Records" value={manifest.record_count} />
                <KeyValue label="Source type" value={manifest.source?.kind} />
            {/if}
        </KeyValues>
        {#if isDataset}
            {#if !blocked}
                {#key manifest.id}<DatasetHistory dataset={manifest.id} />{/key}
            {/if}
            {#if !blocked && manifest.reviewed_upload && !manifest.training_variants && !manifest.files["train.dpo.jsonl"] && !manifest.trace_source && studio.workspace?.workspace_role !== "viewer"}
                {#key manifest.id}
                    <TrainingVariants
                        source={{
                            ...manifest,
                            project: policy?.project,
                            metric: manifest.spec?.metric ?? manifest.metric,
                        }}
                        reviewer={studio.session?.email || "operator-token"}
                        disabled={blocked}
                        bind:reviewing
                        allowDrafts={studio.connected &&
                            !studio.workspace?.synthetic_only &&
                            !studio.managed.error &&
                            !studio.managed.catalog?.synthetic_only &&
                            (studio.managed.catalog?.customer_uploads ===
                                true ||
                                !studio.managed.catalog?.project)}
                        useDataset={async (d) => {
                            if (!current()) return;
                            await studio.refresh();
                            if (current()) openArtifact(studio, d);
                        }}
                    />
                {/key}
            {/if}
            {#if studio.managed.catalog?.local_dataset_lora && manifest.reviewed_upload && manifest.spec?.metric === "exact_match" && !manifest.files["train.dpo.jsonl"] && !manifest.trace_source && studio.workspace?.workspace_role !== "viewer" && !blocked && !reviewing}
                {#key manifest.id}<LocalLora dataset={manifest.id} />{/key}
            {/if}
            {#if !blocked && !reviewing}
                {#key ref.id}<AttachDataset
                        datasetId={ref.id}
                        disabled={withdrawing || confirming}
                    />{/key}
            {/if}
            {#if studio.workspace?.workspace_role !== "viewer"}
                {@const reason = benchmarkRestriction(manifest)}
                {#if reason && !blocked}
                    <p class="text-sm text-muted-foreground">{reason}</p>
                {:else}
                    <DatasetComparison dataset={ref.id} disabled={blocked} />
                {/if}
                <div class="flex flex-col gap-2">
                    <div class="flex flex-wrap gap-2">
                        <ActionButton
                            disabled={blocked}
                            title={blockedTitle}
                            action={() =>
                                openNewPlan(studio, {
                                    kind: "evaluation",
                                    datasetId: ref.id,
                                })}
                        >
                            Evaluate this dataset
                        </ActionButton>
                        <ActionButton
                            variant="outline"
                            disabled={blocked}
                            title={blockedTitle}
                            action={() =>
                                openNewLearningDraft(studio, {
                                    datasetId: ref.id,
                                })}
                        >
                            Train with these examples
                        </ActionButton>
                    </div>
                    <p class="text-xs text-muted-foreground">
                        Compare the base model first. Training can wait if it
                        already passes.
                    </p>
                </div>
            {/if}
            <section class="flex flex-col gap-2">
                <h3 class="text-sm font-medium">Lineage</h3>
                <ul class="flex flex-col gap-1 text-sm">
                    {#each sources as source, index (source.id ?? index)}
                        <li class="flex flex-wrap items-center gap-2">
                            {#if source.id}
                                {@const id = source.id}
                                <Button
                                    variant="link"
                                    class="h-auto p-0"
                                    onclick={() =>
                                        openArtifact(studio, {
                                            kind: "snapshots",
                                            id,
                                            name: source.name,
                                        })}
                                >
                                    {source.name || "Source " + (index + 1)}
                                </Button>
                            {:else}
                                {source.name ?? ""}
                            {/if}
                        </li>
                    {/each}
                </ul>
                <p class="text-xs text-muted-foreground">
                    lineage.jsonl maps every example to its source record and
                    split.
                </p>
            </section>
        {:else}
            <div>
                <Button
                    disabled={blocked}
                    title={blockedTitle}
                    onclick={() => openBuild(studio, ref.id)}
                >
                    Prepare these examples
                </Button>
            </div>
            <section class="flex flex-col gap-2" aria-live="polite">
                <h3 class="text-sm font-medium">Preview</h3>
                {#if blocked}
                    <p class="text-sm text-muted-foreground">
                        Preview unavailable. Check the source permissions above.
                    </p>
                {:else if preview}
                    <PreviewTable {preview} />
                {:else if previewError}
                    <p class="text-sm text-destructive">
                        The preview could not be loaded: {previewError}
                    </p>
                {:else}
                    <Skeleton class="h-16 w-full" />
                {/if}
            </section>
        {/if}
        <section class="flex flex-col gap-2">
            <div class="flex items-center justify-between gap-2">
                <h3 class="text-sm font-medium">Files</h3>
                <ActionButton variant="ghost" size="sm" action={verify}>
                    Verify integrity
                </ActionButton>
            </div>
            <ul class="flex flex-col divide-y rounded-md border">
                {#each artifactFiles(manifest) as name (name)}
                    <li
                        class="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
                    >
                        <div class="flex min-w-0 flex-col">
                            <span class="font-mono text-xs break-all">
                                {name}
                            </span>
                        </div>
                        <ActionButton
                            variant="outline"
                            size="sm"
                            disabled={blocked}
                            title={blockedTitle}
                            aria-label="Download {name}"
                            action={() => download(name)}
                        >
                            <DownloadIcon data-icon="inline-start" />
                            Download
                        </ActionButton>
                    </li>
                {/each}
            </ul>
        </section>
        <Collapsible.Root>
            <Collapsible.Trigger
                class={cn(
                    buttonVariants({ variant: "ghost", size: "sm" }),
                    "group/permissions -ml-2.5",
                )}
            >
                <ChevronRightIcon
                    data-icon="inline-start"
                    class="transition-transform group-data-[state=open]/permissions:rotate-90"
                />
                Data permissions & sources
            </Collapsible.Trigger>
            <Collapsible.Content>
                <div class="flex flex-col gap-3 pt-2">
                    <KeyValues>
                        <KeyValue label="Tenant" value={policy?.tenant} />
                        <KeyValue label="ID" value={manifest.id} />
                        {#if isDataset}
                            <KeyValue
                                label="Split method"
                                value={manifest.split_method}
                            />
                            {#if typeof manifest.spec?.split_seed === "string"}
                                <KeyValue
                                    label="Split seed"
                                    value={manifest.spec.split_seed}
                                />
                            {/if}
                        {/if}
                        <KeyValue
                            label="Permitted principals"
                            value={policy?.principals?.join(", ")}
                        />
                    </KeyValues>
                    <ul class="flex flex-col gap-2 text-sm">
                        {#each sources as source, index (source.id ?? index)}
                            <li class="flex flex-col">
                                <strong class="font-medium">
                                    {source.name ?? ""}
                                </strong>
                                <small class="text-xs text-muted-foreground">
                                    Approved by {source.policy?.approved_by ??
                                        "—"} · {source.policy?.allowed_uses?.join(
                                        ", ",
                                    ) ?? ""}
                                </small>
                                <small class="text-xs text-muted-foreground">
                                    {source.policy?.rights_ref ?? ""}
                                </small>
                            </li>
                        {/each}
                    </ul>
                    {#if isDataset && manifest.withdrawal_supported && manifest.reviewed_upload && sources.length === 1 && sources[0]?.id && studio.workspace?.workspace_role !== "viewer"}
                        {@const snapshot = sources[0].id}
                        {#if showingImpact || confirming}
                            {#key blocked ? "blocked" : confirming ? "confirm" : "read"}
                                <UploadImpact
                                    dataset={ref.id}
                                    {snapshot}
                                    {current}
                                />
                            {/key}
                        {:else}
                            <Button
                                size="sm"
                                class="self-start"
                                variant="outline"
                                onclick={() => (showingImpact = true)}
                            >
                                Review source use
                            </Button>
                        {/if}
                        {#if confirming && !blocked}
                            <div
                                class="flex flex-col gap-2 rounded-md border p-3"
                            >
                                <p class="text-sm font-medium">
                                    Withdraw approval for this upload?
                                </p>
                                <p class="text-sm text-muted-foreground">
                                    This permanently blocks new training,
                                    evaluations and downloads for this source
                                    and its variants. Active managed runs using
                                    this source will stop at their next
                                    permission check. You may lose progress and
                                    still pay for time used. Exported copies
                                    remain outside Studio.
                                </p>
                                <div class="flex flex-wrap gap-2">
                                    <Button
                                        size="sm"
                                        variant="outline"
                                        disabled={withdrawing}
                                        onclick={() => (confirming = false)}
                                    >
                                        Keep approval
                                    </Button>
                                    <ActionButton
                                        size="sm"
                                        variant="destructive"
                                        action={() => withdraw(snapshot)}
                                    >
                                        Confirm withdrawal
                                    </ActionButton>
                                </div>
                            </div>
                        {:else if !blocked}
                            <Button
                                size="sm"
                                class="self-start"
                                variant="outline"
                                onclick={() => (confirming = true)}
                            >
                                Withdraw upload approval
                            </Button>
                        {/if}
                    {/if}
                </div>
            </Collapsible.Content>
        </Collapsible.Root>
        <details class="group text-sm">
            <summary class="cursor-pointer py-1 font-medium">
                File checksums
            </summary>
            <div class="mt-2 grid gap-3 rounded-md border p-3">
                {#each Object.entries(manifest.files) as [file, checksum] (file)}
                    <div class="min-w-0">
                        <p class="text-xs font-medium">{file} · SHA-256</p>
                        <code
                            class="text-xs break-all text-muted-foreground select-all"
                        >
                            {checksum}
                        </code>
                    </div>
                {/each}
            </div>
        </details>
        <RawDetails value={manifest} title="Manifest" />
    </div>
{/if}
