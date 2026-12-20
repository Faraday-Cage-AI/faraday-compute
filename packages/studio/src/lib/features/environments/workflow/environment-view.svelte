<!--
    @component
    A workflow environment: its saved work and next step, the evaluation rules, and the
    data version's tools, training files, approvals and manifest. The data and its saved
    work load together; saved work that fails to load leaves the data available, and data
    that fails to load offers to try again. A source whose permission blocks new use keeps
    its counts but disables comparisons, training drafts, downloads and rules.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import DownloadIcon from "@lucide/svelte/icons/download";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { downloadArtifactFile } from "#lib/features/data/artifact.ts";
    import DraftDisclosure from "#lib/features/training/draft-disclosure.svelte";
    import { openNewLearningDraft } from "#lib/features/training/open.ts";
    import { labelStatus, short } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { compareEnvironment, openWorkflowRules } from "../open.ts";
    import SourcePermissionNote from "../source-permission-note.svelte";
    import { sourceUseDisabledReason } from "../source-permission.ts";
    import type { WorkflowActivity, WorkflowEnvironment } from "./types.ts";
    import { environmentFacts } from "./workflow.ts";
    import WorkflowOverview from "./workflow-overview.svelte";
    import { showTraceEnvironmentPlan } from "../../traces/detail/environment-plan.ts";
    import type { TraceEnvironmentPlan } from "../../traces/detail/types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let environment = $state<WorkflowEnvironment | null>(null);
    let activity = $state<WorkflowActivity | null>(null);
    let failed = $state(false);
    let loading = $state(true);
    let verified = $state("");
    async function checkUpdates() {
        const next = await studio.api<{
            added: number;
            duplicates: number;
            plan: TraceEnvironmentPlan | null;
        }>("/v1/traces/environments/" + encodeURIComponent(id) + "/updates");
        if (!open()) return;
        const skipped = next.duplicates
            ? " · " + next.duplicates + " duplicate rows skipped"
            : "";
        if (!next.plan) {
            studio.notify("No new compatible approvals" + skipped);
            return;
        }
        studio.traceEnvironmentPreview = {
            plan: next.plan,
            epoch,
            started: false,
        };
        showTraceEnvironmentPlan(studio, next.plan);
        studio.notify(next.added + " new approved examples" + skipped);
    }
    let reads = 0;
    let disposed = false;

    const blockedReason = $derived(
        sourceUseDisabledReason(environment?.source_eligibility),
    );
    const blocked = $derived(blockedReason !== undefined);

    /** Whether this view is still the open record on the same connection. */
    const open = () =>
        !disposed &&
        studio.connected &&
        studio.epoch === epoch &&
        studio.detail?.key === detail.key;

    async function load() {
        const read = ++reads;
        const generation = studio.viewGeneration;
        loading = true;
        if (failed)
            studio.retitleDetail(
                detail.key,
                "Workflow environment",
                "Workflow environment",
            );
        const path = `/v1/environments/${encodeURIComponent(id)}`;
        const [record, saved] = await Promise.allSettled([
            studio.api<WorkflowEnvironment>(path),
            studio.api<WorkflowActivity>(`${path}/activity`),
        ]);
        if (read !== reads) return;
        loading = false;
        if (!open() || studio.viewGeneration !== generation) return;
        if (record.status === "rejected") {
            failed = true;
            environment = null;
            studio.retitleDetail(
                detail.key,
                "Workflow unavailable",
                "Try again",
            );
            return;
        }
        const e = record.value;
        failed = false;
        environment = e;
        activity = saved.status === "fulfilled" ? saved.value : null;
        studio.selected = {
            type: "artifact",
            kind: "environments",
            id,
            record: e,
        };
        studio.retitleDetail(detail.key, e.spec.name, "Workflow environment");
    }

    async function verify() {
        const result = await studio.post<{ checked: number }>(
            `/v1/environments/${encodeURIComponent(id)}/verify`,
        );
        if (!open()) return;
        verified = `${result.checked} reference paths passed. No model called. This checks the recorded tasks and grader, not model quality.`;
    }

    async function download(e: WorkflowEnvironment, file: string) {
        await downloadArtifactFile(
            studio,
            { kind: "environments", id: e.id },
            { id: e.id, kind: "environments", files: e.files },
            file,
            open,
        );
    }

    onMount(() => {
        void load();
        return () => {
            disposed = true;
            reads++;
        };
    });
</script>

{#if failed}
    <div class="flex flex-col items-start gap-3">
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Description>
                This data version could not be loaded. Refresh to check its
                availability.
            </Alert.Description>
        </Alert.Root>
        <ActionButton variant="outline" disabled={loading} action={load}>
            Try again
        </ActionButton>
    </div>
{:else if !environment}
    <div class="flex flex-col gap-2" aria-busy="true">
        <p class="text-sm text-muted-foreground" role="status">
            Loading this data version and its saved work…
        </p>
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const e = environment}
    <div class="flex flex-col gap-5" aria-busy={loading || undefined}>
        <div class="flex flex-wrap gap-1">
            <StatusBadge status={e.evidence_kind} />
            <Badge variant="secondary">Group-separated</Badge>
        </div>
        <WorkflowOverview environment={e} {activity} onrefresh={load} />
        <div class="flex flex-wrap gap-2">
            {#if e.trace_source}
                <ActionButton
                    variant="outline"
                    disabled={blocked}
                    title={blockedReason}
                    action={checkUpdates}
                >
                    Check for new feedback
                </ActionButton>
            {/if}
            <Button
                variant="ghost"
                size="sm"
                disabled={blocked}
                title={blockedReason}
                onclick={() => openWorkflowRules(studio, e.id)}
            >
                Evaluation rules
            </Button>
        </div>
        <DraftDisclosure title="Data, tools and training files">
            <div class="flex flex-col gap-4">
                <SourcePermissionNote status={e.source_eligibility} />
                <KeyValues entries={environmentFacts(e, labelStatus)} />
                <div class="flex flex-wrap gap-2">
                    <ActionButton
                        disabled={blocked}
                        title={blockedReason}
                        action={() => compareEnvironment(studio, e.id)}
                    >
                        Compare models
                    </ActionButton>
                    <ActionButton
                        variant="outline"
                        disabled={blocked}
                        title={blockedReason}
                        action={verify}
                    >
                        Check recorded paths
                    </ActionButton>
                </div>
                <div aria-live="polite">
                    {#if verified}
                        <p class="text-sm text-muted-foreground">{verified}</p>
                    {/if}
                </div>
                <section class="flex flex-col gap-2">
                    <h3 class="text-sm font-medium">Train on this workflow</h3>
                    <p class="text-sm text-muted-foreground">
                        Start by teaching the recorded tool calls and final
                        answers. Then compare the model before trying workflow
                        RL. Both methods use only the training partition.
                    </p>
                    <div class="flex flex-wrap gap-2">
                        <ActionButton
                            variant="outline"
                            disabled={blocked}
                            title={blockedReason}
                            action={() =>
                                openNewLearningDraft(studio, {
                                    method: "sft_env",
                                    datasetId: e.id,
                                })}
                        >
                            Teach this workflow
                        </ActionButton>
                        <ActionButton
                            variant="outline"
                            disabled={blocked}
                            title={blockedReason}
                            action={() =>
                                openNewLearningDraft(studio, {
                                    method: "grpo_env",
                                    datasetId: e.id,
                                })}
                        >
                            Start workflow RL draft
                        </ActionButton>
                    </div>
                    <p class="text-xs text-muted-foreground">
                        Save your learning choices now. Connect compute and
                        review a budget when ready. If RL produces no reward
                        variation within a task, the run stops without exporting
                        a model. Review the baseline or start with workflow SFT.
                    </p>
                </section>
                <DraftDisclosure title="Download training and eval files">
                    <ul class="flex flex-col divide-y rounded-md border">
                        {#each Object.entries(e.files) as [file, hash] (file)}
                            <li
                                class="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
                            >
                                <div class="flex min-w-0 flex-col">
                                    <strong
                                        class="font-mono text-xs font-medium break-all"
                                    >
                                        {file}
                                    </strong>
                                    <small
                                        class="font-mono text-xs text-muted-foreground"
                                    >
                                        {short(hash)}
                                    </small>
                                </div>
                                <ActionButton
                                    variant="outline"
                                    size="sm"
                                    disabled={blocked}
                                    title={blockedReason}
                                    aria-label="Download {file}"
                                    action={() => download(e, file)}
                                >
                                    <DownloadIcon data-icon="inline-start" />
                                    Download
                                </ActionButton>
                            </li>
                        {/each}
                    </ul>
                    <p class="pt-2 text-xs text-muted-foreground">
                        The .eval files test answers given recorded context.
                        Compare models above tests the sequence of tool actions
                        as well.
                    </p>
                </DraftDisclosure>
                <DraftDisclosure title="Data approval and source">
                    <div class="flex flex-col gap-2">
                        <KeyValues
                            entries={[
                                ["Source", e.spec.source_ref],
                                ["Approved by", e.policy.approved_by],
                                ["Rights reference", e.policy.rights_ref],
                                ["Principals", e.policy.principals?.join(", ")],
                                [
                                    "Allowed uses",
                                    e.policy.allowed_uses?.join(", "),
                                ],
                            ]}
                        />
                        {#if e.trace_source}
                            <p class="text-sm">
                                Built from {e.trace_source.reviews.length} reviewed
                                inbox examples. Capture and review hashes are preserved
                                in the manifest.
                            </p>
                            <p class="font-mono text-xs break-all">
                                Export: {e.trace_source.export_id}
                            </p>
                            <p class="text-xs text-muted-foreground">
                                Files are retained separately. Source expiry or
                                withdrawal blocks new downloads, benchmarks and
                                managed training from this copy.
                                Already-authorized work and external copies need
                                separate review.
                            </p>
                        {/if}
                        <p class="text-xs text-muted-foreground">
                            These are operator declarations. Redact sensitive
                            fields before import. Per-user enterprise access
                            control is not enabled.
                        </p>
                    </div>
                </DraftDisclosure>
                {#if e.boundary}
                    <p class="text-sm text-muted-foreground">{e.boundary}</p>
                {/if}
                <RawDetails value={e} title="Package manifest and hashes" />
            </div>
        </DraftDisclosure>
    </div>
{/if}
