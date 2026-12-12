<!--
    @component
    A plan's detail: its state, source permission, provenance and budget, the reads and
    downloads it offers, its configuration and manifest, and approval, submission and
    namespace deletion. Controls that a blocked source or disabled cluster writes rule out
    stay disabled and say why.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import InfoIcon from "@lucide/svelte/icons/info";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EventList from "#lib/components/studio/event-list.svelte";
    import KeyValue from "#lib/components/studio/key-value.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import SourcePermissionNote from "#lib/features/environments/source-permission-note.svelte";
    import {
        sourceBlockedReason,
        sourceUseBlocked,
    } from "#lib/features/environments/source-permission.ts";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openPlan, openTrainingInputs, planLabel } from "./open.ts";
    import { approvePlan, mutatePlan, preparePlan } from "./plan-forms.ts";
    import type {
        Plan,
        PlanEvents,
        PlanObservation,
        PlanResults,
    } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    type Output =
        | { kind: "status"; value: PlanObservation }
        | { kind: "results"; value: PlanResults }
        | { kind: "events"; value: PlanEvents };

    const studio = useStudio();
    const epoch = studio.epoch;
    const uid = $props.id();
    const writesId = `${uid}-writes`;
    const sourceId = `${uid}-source`;
    const writesOff = "Cluster writes are disabled";

    let plan = $state<Plan | null>(null);
    let failure = $state("");
    let output = $state<Output | null>(null);
    let mounted = false;

    const id = $derived(detail.params?.id ?? "");
    const path = $derived(`/v1/plans/${encodeURIComponent(id)}`);
    const writable = $derived(Boolean(studio.workspace?.apply_enabled));
    const blocked = $derived(sourceUseBlocked(plan?.source_eligibility));
    const provenance = $derived(
        plan?.provenance?.learning_draft_id ? plan.provenance : null,
    );
    const budget = $derived.by(() => {
        if (plan?.spec.kind !== "training") return null;
        const value = plan.spec.compute_budget as
            | { gpu_hourly_usd: number; max_compute_usd: number }
            | null
            | undefined;
        if (!value) return { missing: true as const };
        const timeout = Number(plan.spec.timeout_seconds);
        return {
            missing: false as const,
            estimate: (value.gpu_hourly_usd * timeout) / 3600,
            limit: value.max_compute_usd,
        };
    });

    /** Whether this view's record is still the one on screen. */
    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    const message = (error: unknown) =>
        error instanceof Error ? error.message : String(error);

    async function load() {
        try {
            const record = await studio.api<Plan>(path);
            if (!current()) return;
            plan = record;
            failure = "";
            studio.retitleDetail(
                detail.key,
                record.spec.name,
                planLabel(record),
            );
        } catch (error) {
            if (current()) failure = message(error);
        }
    }

    async function reopen() {
        if (studio.epoch !== epoch) return;
        if (mounted && studio.detail?.key === detail.key) await load();
        else openPlan(studio, { id });
    }

    onMount(() => {
        mounted = true;
        void load();
        return () => {
            mounted = false;
        };
    });

    async function read(kind: Output["kind"]) {
        const value = await studio.api(`${path}/${kind}`);
        if (current()) output = { kind, value } as Output;
    }

    async function download(foundation: boolean) {
        const blob = await studio.api<Blob>(
            `${path}/manifests?foundation_only=${foundation}`,
            { blob: true },
        );
        if (current() && plan)
            studio.saveBlob(
                blob,
                `${plan.spec.name}${foundation ? "-foundation" : ""}.yaml`,
            );
    }

    function openEnvironment(environmentId: string, name: string) {
        studio.openDetail({
            key: `environment:${environmentId}`,
            title: name,
            label: "Workflow environment",
            view: "environment",
            params: { id: environmentId },
        });
    }

    function openLearningDraft(draftId: string) {
        studio.openDetail({
            key: `learning-draft:${draftId}`,
            title: "Learning draft",
            label: "Learning draft",
            view: "learning-draft",
            params: { id: draftId },
        });
    }
</script>

{#if failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This plan could not be loaded.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else if !plan}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-5 w-20" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const record = plan}
    <div class="flex flex-col gap-4">
        <div><StatusBadge status={record.status} /></div>
        <SourcePermissionNote status={record.source_eligibility} />
        {#if provenance}
            {#if provenance.source.kind === "environments"}
                <div>
                    <Button
                        variant="link"
                        size="sm"
                        class="px-0"
                        onclick={() =>
                            openEnvironment(
                                provenance.source.id,
                                provenance.source.name,
                            )}
                    >
                        Back to workflow
                    </Button>
                </div>
            {/if}
            <Alert.Root role="note">
                <InfoIcon />
                <Alert.Title>
                    From learning draft, revision {provenance.revision}
                </Alert.Title>
                <Alert.Description
                    class="flex flex-col items-start gap-1 [&_p:not(:last-child)]:mb-0"
                >
                    <p>
                        {provenance.model_choice} · {provenance.source.name} · {provenance
                            .source.file}
                    </p>
                    <p class="text-xs">{provenance.verification}</p>
                    <Button
                        variant="link"
                        size="sm"
                        class="h-auto px-0"
                        onclick={() =>
                            openLearningDraft(provenance.learning_draft_id)}
                    >
                        Open learning draft
                    </Button>
                </Alert.Description>
            </Alert.Root>
            <RawDetails value={provenance} title="Learning draft provenance" />
        {/if}
        {#if budget?.missing}
            <Alert.Root role="note">
                <InfoIcon />
                <Alert.Title>
                    Add a compute budget in a new plan before submitting
                    training. This draft can be reviewed now.
                </Alert.Title>
            </Alert.Root>
        {:else if budget}
            <Alert.Root role="note">
                <InfoIcon />
                <Alert.Title>
                    Up to ${budget.estimate.toFixed(2)} estimated job compute · ${budget.limit.toFixed(
                        2,
                    )} budget
                </Alert.Title>
                <Alert.Description>
                    Based on your GPU rate and job deadline. Storage, idle
                    cluster costs and termination delays are separate.
                </Alert.Description>
            </Alert.Root>
        {/if}
        <KeyValues>
            <KeyValue label="Plan ID">
                <span class="font-mono text-xs break-all">{record.id}</span>
            </KeyValue>
            <KeyValue
                label="Cluster context"
                value={record.target_context || "Not configured"}
            />
            <KeyValue label="Namespace">
                <span class="font-mono text-xs">{record.namespace}</span>
            </KeyValue>
            <KeyValue label="Digest">
                <span class="font-mono text-xs break-all">{record.digest}</span>
            </KeyValue>
            <KeyValue label="Created" value={timestamp(record.created_at)} />
            {#if record.endpoint}
                <KeyValue label="Planned endpoint">
                    <span class="font-mono text-xs break-all">
                        {record.endpoint}
                    </span>
                </KeyValue>
            {/if}
        </KeyValues>
        {#if blocked}
            <p id={sourceId} class="text-sm text-muted-foreground">
                {sourceBlockedReason}.
            </p>
        {/if}
        <div class="flex flex-wrap gap-2">
            <ActionButton variant="outline" action={() => read("status")}>
                Check live status
            </ActionButton>
            {#if record.spec.kind === "evaluation"}
                <ActionButton variant="outline" action={() => read("results")}>
                    Collect results
                </ActionButton>
            {/if}
            <ActionButton variant="outline" action={() => read("events")}>
                Audit trail
            </ActionButton>
            <ActionButton
                variant="outline"
                disabled={blocked}
                title={blocked ? sourceBlockedReason : undefined}
                aria-describedby={blocked ? sourceId : undefined}
                action={() => download(false)}
            >
                Download YAML
            </ActionButton>
            <ActionButton variant="outline" action={() => download(true)}>
                Foundation YAML
            </ActionButton>
            <ActionButton
                variant="outline"
                action={() => preparePlan(studio, record)}
            >
                Prepare storage
            </ActionButton>
            {#if record.spec.kind === "training" && record.provenance?.source}
                <ActionButton
                    disabled={blocked}
                    title={blocked ? sourceBlockedReason : undefined}
                    aria-describedby={blocked ? sourceId : undefined}
                    action={() => openTrainingInputs(studio, record)}
                >
                    Stage inputs
                </ActionButton>
            {/if}
        </div>
        <div aria-live="polite" class="flex flex-col gap-3 empty:hidden">
            {#if output?.kind === "status"}
                <h3 class="text-sm font-medium">Live status</h3>
                <div><StatusBadge status={output.value.phase} /></div>
                <p class="text-sm text-muted-foreground">
                    Observed {timestamp(output.value.observed_at)}. Saved plan
                    state: {output.value.plan_status}.
                </p>
                <RawDetails value={output.value} title="Status details" />
            {:else if output?.kind === "results"}
                <h3 class="text-sm font-medium">Evaluation results</h3>
                <div>
                    <StatusBadge
                        status={output.value.gate_passed ? "passed" : "blocked"}
                    />
                </div>
                <KeyValues
                    entries={[
                        ["Score", `${(output.value.score * 100).toFixed(1)}%`],
                        ["Cases", output.value.total],
                        ["Errors", output.value.errors],
                    ]}
                />
                <RawDetails value={output.value} title="Complete results" />
            {:else if output?.kind === "events"}
                <h3 class="text-sm font-medium">Audit trail</h3>
                <EventList events={output.value} />
            {/if}
        </div>
        <div class="flex flex-col">
            <RawDetails value={record.spec} title="Configuration" />
            <RawDetails
                value={record.manifests}
                title="Kubernetes manifest ({record.manifests
                    .length} resources)"
            />
        </div>
        <div class="flex flex-wrap gap-2 border-t pt-4">
            {#if record.status === "draft"}
                <ActionButton
                    disabled={blocked}
                    title={blocked ? sourceBlockedReason : undefined}
                    aria-describedby={blocked ? sourceId : undefined}
                    action={() => approvePlan(studio, record, reopen)}
                >
                    Review and approve
                </ActionButton>
            {/if}
            {#if record.status === "approved"}
                <ActionButton
                    disabled={blocked || !writable}
                    title={blocked
                        ? sourceBlockedReason
                        : writable
                          ? undefined
                          : writesOff}
                    aria-describedby={blocked
                        ? sourceId
                        : writable
                          ? undefined
                          : writesId}
                    action={() => mutatePlan(studio, record, false, reopen)}
                >
                    Submit to cluster
                </ActionButton>
            {/if}
            <ActionButton
                variant="destructive"
                disabled={!writable}
                title={writable ? undefined : writesOff}
                aria-describedby={writable ? undefined : writesId}
                action={() => mutatePlan(studio, record, true, reopen)}
            >
                Delete namespace
            </ActionButton>
        </div>
        {#if !writable}
            <p id={writesId} class="text-sm text-muted-foreground">
                Cluster writes are disabled on this instance. Approval saves a
                decision; it does not start the workload.
            </p>
        {/if}
    </div>
{/if}
