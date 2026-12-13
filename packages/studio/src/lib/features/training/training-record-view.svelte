<!--
    @component
    A recorded cloud run: its evaluation against the base model, execution, data and
    weights, and provenance. A record is evidence of a finished job; it offers no serving
    action and approves no release.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import DraftDisclosure from "./draft-disclosure.svelte";
    import { managedMoney } from "./managed.ts";
    import { trainingRecordLabel } from "./open.ts";
    import {
        belowBaseModel,
        hostingOutcome,
        recordSeconds,
        type TrainingRecord,
    } from "./records.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;

    let record = $state<TrainingRecord | null>(null);
    let failure = $state("");

    const id = $derived(detail.params?.id ?? "");

    const current = () =>
        studio.epoch === epoch &&
        studio.connected &&
        studio.detail?.key === detail.key;

    onMount(() => {
        void load();
    });

    async function load() {
        try {
            const loaded = await studio.api<TrainingRecord>(
                `/v1/training-records/${encodeURIComponent(id)}`,
            );
            if (!current()) return;
            record = loaded;
            failure = "";
            studio.selected = { type: "recorded-training", id: loaded.id };
            studio.retitleDetail(
                detail.key,
                loaded.spec.name,
                trainingRecordLabel(loaded.spec.model),
            );
        } catch (error) {
            if (current())
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }
</script>

{#if failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This recorded run could not be loaded.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-5 w-20" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const r = record}
    {@const s = r.spec}
    {@const e = s.evaluation}
    {@const below = belowBaseModel(s)}
    <div class="flex flex-col gap-4">
        <div class="flex flex-wrap gap-2">
            <Badge variant="success">Training completed</Badge>
            <Badge variant="secondary">Not serving</Badge>
            {#if s.evidence_kind}
                <StatusBadge status={s.evidence_kind} />
            {/if}
        </div>
        {#if s.task}
            <p class="text-sm">{s.task}</p>
        {/if}
        <dl class="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {#each [["Base model", `${e.baseline_passed} / ${e.total}`], ["After training", `${e.trained_passed} / ${e.total}`], ["Optimizer steps", String(s.optimizer_steps ?? "—")], ["Training estimate", managedMoney(s.training_compute_estimate_usd)]] as [label, value] (label)}
                <div class="flex flex-col gap-0.5 rounded-lg border p-3">
                    <dt class="text-xs text-muted-foreground">{label}</dt>
                    <dd class="font-medium">{value}</dd>
                </div>
            {/each}
        </dl>
        {#if below}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Title>
                    Quality fell below the base model. This record does not
                    approve a release or enable inference.
                </Alert.Title>
            </Alert.Root>
        {:else}
            <p class="text-sm text-muted-foreground">
                This record does not approve a release or enable inference.
            </p>
        {/if}
        <section class="flex flex-col gap-2">
            <h3 class="text-sm font-medium">Execution</h3>
            <KeyValues
                entries={[
                    ["Cloud job", s.provider_job_name],
                    ["Completed", timestamp(s.completed_at)],
                    ["Compute", `${s.instance_type} · ${s.accelerator}`],
                    ["Region", s.region],
                    ["Program time", recordSeconds(s.program_seconds)],
                    [
                        "Time including provisioning",
                        recordSeconds(s.elapsed_seconds),
                    ],
                    [
                        "Billable training time",
                        recordSeconds(s.billable_seconds),
                    ],
                    [
                        "Hosting",
                        `${hostingOutcome(s.hosting_outcome)} · ${s.hosting_attempts ?? 0} attempts`,
                    ],
                ]}
            />
            <p class="text-sm text-muted-foreground">
                The estimate covers this successful training job. Failed hosting
                attempts, storage and shared infrastructure are separate; the
                invoice is not reconciled.
            </p>
        </section>
        <section class="flex flex-col gap-2">
            <h3 class="text-sm font-medium">Data and weights</h3>
            <KeyValues
                class="[&_dd]:font-mono [&_dd]:text-xs [&_dd]:break-all"
                entries={[
                    [
                        "Train / dev / test",
                        `${s.train_examples} / ${s.dev_examples} / ${s.test_examples}`,
                    ],
                    ["Model revision", s.model_revision],
                    ["Model archive", s.artifact_ref],
                    ["Training data SHA-256", s.training_dataset_sha256],
                    ["Evaluation SHA-256", e.dataset_sha256],
                    ["Artifact manifest SHA-256", s.artifact_sha256],
                ]}
            />
            <p class="text-sm text-muted-foreground">
                Archive location and hashes are recorded evidence. Storage
                availability and file contents have not been reverified by this
                import.
            </p>
        </section>
        <DraftDisclosure title="Provenance">
            <KeyValues
                entries={[
                    ["Observed", timestamp(s.observed_at)],
                    ["Imported", timestamp(r.imported_at)],
                    ["Imported by", r.imported_by],
                    ["Data permission", s.data_permission_ref],
                    ["Price reference", s.price_ref],
                    ["Source receipt SHA-256", s.source_receipt_sha256],
                    ["Record digest", r.digest],
                ]}
            />
        </DraftDisclosure>
    </div>
{/if}
