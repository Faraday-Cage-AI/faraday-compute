<!--
    @component
    A recorded cloud run: its evaluation against the baseline, execution, data and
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
    {@const observations = r.measurements ?? []}
    {@const rows = [
        ...(e.benchmarks ?? []),
        ...observations.map((o) => o.benchmark),
    ]}
    <div class="flex flex-col gap-4">
        <div class="flex flex-wrap gap-2">
            <Badge variant="success">Training completed</Badge>
            <Badge variant="secondary">Not serving</Badge>
            {#if s.evidence_kind}
                <StatusBadge status={s.evidence_kind} />
            {/if}
        </div>
        {#if r.measurement_error}
            <p role="alert" class="text-sm text-destructive">
                A benchmark failed verification and is hidden.
            </p>
        {/if}
        {#if s.task && observations.length}
            <details class="text-sm">
                <summary class="cursor-pointer font-medium">
                    Original run notes
                </summary>
                <p class="mt-1 text-muted-foreground">{s.task}</p>
            </details>
        {:else if s.task}
            <p class="text-sm">{s.task}</p>
        {/if}
        <dl class="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {#each [["Baseline", `${e.baseline_passed} / ${e.total}`], ["After training", `${e.trained_passed} / ${e.total}`], ["Optimizer steps", String(s.optimizer_steps ?? "—")], ["Training estimate", managedMoney(s.training_compute_estimate_usd)]] as [label, value] (label)}
                <div class="flex flex-col gap-0.5 rounded-lg border p-3">
                    <dt class="text-xs text-muted-foreground">{label}</dt>
                    <dd class="font-medium">{value}</dd>
                </div>
            {/each}
        </dl>
        {#if rows.length}
            <section class="flex min-w-0 flex-col gap-2">
                <h3 class="text-sm font-medium">Held-out tasks</h3>
                <div class="overflow-x-auto rounded-lg border">
                    <table class="w-full text-right text-xs tabular-nums">
                        <thead class="bg-muted/40 text-muted-foreground">
                            <tr>
                                <th class="p-2 text-left">Model</th>
                                <th class="p-2">Passed</th>
                                <th class="p-2">P50</th>
                                <th class="p-2">P95</th>
                                <th class="p-2">Compute</th>
                            </tr>
                        </thead>
                        <tbody>
                            {#each rows as row (row)}
                                <tr class="border-t">
                                    <th
                                        class="max-w-52 p-2 text-left font-medium"
                                    >
                                        <span class="break-words">
                                            {row.model.split("/").at(-1)} · {row.precision.toUpperCase()}
                                        </span>
                                        <span
                                            class="block font-normal text-muted-foreground"
                                        >
                                            {{
                                                base: "Base",
                                                trained: "Trained",
                                                packed: "Quantized",
                                                reference: "Reference",
                                            }[row.variant]} · {row.scope} · {row.gpu_count}
                                            GPU{row.gpu_count === 1 ? "" : "s"} ·
                                            batch {row.batch_size}
                                            <span class="block">
                                                {row.instance_type}
                                            </span>
                                        </span>
                                    </th>
                                    <td class="p-2 whitespace-nowrap">
                                        {row.passed} / {row.total}
                                    </td>
                                    <td class="p-2">
                                        {(row.p50_task_ms / 1000).toFixed(2)}s
                                    </td>
                                    <td class="p-2">
                                        {(row.p95_task_ms / 1000).toFixed(2)}s
                                    </td>
                                    <td class="p-2">
                                        ${Number(
                                            row.active_compute_estimate_usd,
                                        ).toFixed(5)}
                                    </td>
                                </tr>
                            {/each}
                        </tbody>
                    </table>
                </div>
                <p class="text-xs text-muted-foreground">
                    Latency covers each task. Compute estimates cover the timed
                    pass and exclude startup. Endpoint times include the network
                    round trip.
                </p>
            </section>
        {/if}
        {#if observations.length}
            <section class="flex flex-col gap-2">
                <h3 class="text-sm font-medium">Follow-up runs</h3>
                <div class="divide-y rounded-lg border">
                    {#each observations as item (item)}
                        {@const b = item.benchmark}
                        <div
                            class="flex flex-wrap items-baseline justify-between gap-2 p-3 text-xs"
                        >
                            <div class="min-w-0">
                                <p class="font-medium break-words">
                                    {b.model.split("/").at(-1)} · {b.precision.toUpperCase()}
                                    · {b.instance_type}
                                </p>
                                <p class="mt-1 text-muted-foreground">
                                    {timestamp(item.observed_at)} · {recordSeconds(
                                        item.compute_seconds,
                                    )}
                                    {item.cost_basis === "billable"
                                        ? "billed"
                                        : "from request to removal"}
                                    {#if item.startup_seconds != null}
                                        · {recordSeconds(item.startup_seconds)} startup{/if}
                                </p>
                            </div>
                            <p class="font-medium tabular-nums">
                                ${Number(item.compute_estimate_usd).toFixed(5)} est.
                            </p>
                            {#if item.worker_http}
                                <p class="w-full text-muted-foreground">
                                    Private HTTP test inside the worker. No
                                    external endpoint.
                                </p>
                            {/if}
                            {#if item.earlier_placements?.length}
                                <details class="w-full">
                                    <summary class="cursor-pointer">
                                        Earlier attempts ({item
                                            .earlier_placements.length})
                                    </summary>
                                    {#each item.earlier_placements as attempt (attempt)}
                                        <p class="mt-1 text-muted-foreground">
                                            {{
                                                capacity_unavailable:
                                                    "No capacity",
                                                stopped_before_allocation:
                                                    "Stopped in queue",
                                                worker_startup_failed:
                                                    "Worker startup failed",
                                            }[attempt.outcome]} · {recordSeconds(
                                                attempt.elapsed_seconds,
                                            )} · up to ${Number(
                                                attempt.compute_upper_bound_usd,
                                            ).toFixed(5)} extra
                                        </p>
                                    {/each}
                                </details>
                            {/if}
                        </div>
                    {/each}
                </div>
                <p class="text-xs text-muted-foreground">
                    Each estimate includes the timed pass above.
                </p>
            </section>
        {/if}
        {#if below}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Title>
                    Quality fell below the baseline. This record does not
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
                Training only. Hosting, storage and shared infrastructure are
                separate. The invoice is not reconciled.
            </p>
        </section>
        <KeyValues
            entries={[
                [
                    "Train / dev / test",
                    `${s.train_examples} / ${s.dev_examples} / ${s.test_examples}`,
                ],
            ]}
        />
        <DraftDisclosure title="Provenance">
            <KeyValues
                class="[&_dd]:font-mono [&_dd]:text-xs [&_dd]:break-all"
                entries={[
                    ["Cloud job", s.provider_job_name],
                    ["Model revision", s.model_revision],
                    ["Model archive", s.artifact_ref],
                    ["Training data SHA-256", s.training_dataset_sha256],
                    ["Evaluation SHA-256", e.dataset_sha256],
                    ["Artifact manifest SHA-256", s.artifact_sha256],
                ]}
            />
            <p class="text-sm text-muted-foreground">
                Archive location and hashes were recorded at import. Storage and
                file contents have not been reverified.
            </p>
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
