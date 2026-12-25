<!--
    @component
    A saved learning draft: its data, method and model, the training runs started from
    it and whether another can start, its job plan, data approvals, revision history and
    CLI commands. Availability can fail to load without hiding the saved choices, and a
    stale or blocked draft never enables "Start training run".
-->
<script lang="ts">
    import { onMount } from "svelte";
    import InfoIcon from "@lucide/svelte/icons/info";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import { goto } from "$app/navigation";
    import { resolve } from "$app/paths";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import KeyValue from "#lib/components/studio/key-value.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import DatasetBenchmarks from "#lib/features/data/dataset-benchmarks.svelte";
    import type { ArtifactManifest } from "#lib/features/data/types.ts";
    import { compareEnvironment } from "#lib/features/environments/open.ts";
    import { openNewPlan } from "#lib/features/plans/new-plan.ts";
    import { openPlan } from "#lib/features/plans/open.ts";
    import type { LearningDraftForPlan } from "#lib/features/plans/plan-fields.ts";
    import { date, labelStatus, short, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import DraftDisclosure from "./draft-disclosure.svelte";
    import ImprovementPanel from "./improvement-panel.svelte";
    import {
        draftCommands,
        draftEventLink,
        draftMethodName,
        draftRunsView,
        needsDataset,
        type DraftEvent,
        type DraftReadiness,
        type DraftRecord,
    } from "./drafts.ts";
    import { managedStatusLabel, managedStatusTone } from "./managed.ts";
    import { isTrainingMethod } from "./methods.ts";
    import {
        openManagedRun,
        openManagedRunForm,
        openNewLearningDraft,
    } from "./open.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;

    let draft = $state<DraftRecord | null>(null);
    let readiness = $state<DraftReadiness | null>(null);
    let trialDigest = $state("");
    let resultsOpen = $state(false);
    let failure = $state("");
    let events = $state<DraftEvent[] | null>(null);
    let noCluster = $state(false);
    let loads = 0;
    let actions = 0;

    const id = $derived(detail.params?.id ?? "");
    const path = $derived(`/v1/training-drafts/${encodeURIComponent(id)}`);
    const runs = $derived(
        draft && readiness
            ? draftRunsView(draft, readiness, Boolean(studio.managed.pending))
            : null,
    );

    /** Whether this view's draft is still the one on screen, in the same connection. */
    const current = () =>
        studio.epoch === epoch &&
        studio.connected &&
        studio.detail?.key === detail.key;

    const message = (error: unknown) =>
        error instanceof Error ? error.message : String(error);

    async function load() {
        const at = ++loads;
        try {
            const [record, ready] = await Promise.all([
                studio.api<DraftRecord>(path),
                studio
                    .api<DraftReadiness>(
                        `/v1/managed-runs/drafts/${encodeURIComponent(id)}`,
                    )
                    .catch(() => null),
            ]);
            if (at !== loads || !current()) return;
            if (record.digest !== draft?.digest) resultsOpen = false;
            draft = record;
            readiness = ready;
            failure = "";
            studio.selected = {
                type: "training-draft",
                id: record.id,
                record,
            };
            studio.retitleDetail(detail.key, record.spec.name);
        } catch (error) {
            if (at === loads && current()) failure = message(error);
        }
    }

    onMount(() => {
        void load();
    });

    /** The saved draft read again, or null when the view changed meanwhile. */
    async function fresh(): Promise<DraftRecord | null> {
        const at = ++actions;
        const record = await studio.api<DraftRecord>(path);
        return at === actions && current() ? record : null;
    }

    async function verifyDataset(
        saved: DraftRecord,
        version: ArtifactManifest,
    ) {
        if (!current()) return false;
        const record = await studio.api<DraftRecord>(path);
        const data = record.source;
        return (
            current() &&
            draft?.digest === saved.digest &&
            record.id === id &&
            record.digest === saved.digest &&
            record.revision === saved.revision &&
            record.spec.source?.kind === "datasets" &&
            record.spec.source.id === version.id &&
            data?.kind === "datasets" &&
            data.id === version.id &&
            !!data.file &&
            data.file === saved.source?.file &&
            /^[a-f0-9]{64}$/.test(data.sha256 ?? "") &&
            data.sha256 === saved.source.sha256 &&
            version.files?.[data.file] === data.sha256
        );
    }

    async function edit() {
        const record = await fresh();
        if (!record) return;
        openNewLearningDraft(studio, {
            method: isTrainingMethod(record.spec.method)
                ? record.spec.method
                : undefined,
            datasetId: record.spec.source?.id,
            previous: record,
        });
    }

    async function addExamples(saved: DraftRecord) {
        const record = await fresh();
        if (!record || studio.workspace?.workspace_role === "viewer") return;
        if (record.digest !== saved.digest || !needsDataset(record)) {
            await load();
            return studio.notify(
                "This draft changed. Review its latest revision before adding examples.",
                true,
            );
        }
        if (studio.page !== "training") await goto(resolve("/(app)/training"));
        else studio.closeDetail();
        if (
            studio.epoch !== epoch ||
            !studio.connected ||
            studio.page !== "training" ||
            studio.detail ||
            studio.form
        )
            return;
        studio.managed.draftUpload = {
            epoch,
            id: record.id,
            digest: record.digest,
            name: record.spec.name,
            method: record.spec.method,
        };
    }

    async function startRun() {
        const record = await fresh();
        if (record) openManagedRunForm(studio, { draft: record });
    }

    async function connectCompute() {
        const record = await fresh();
        if (!record) return;
        if (!record.ready_for_setup || !record.source) return load();
        if (!studio.workspace?.cluster_configured) {
            noCluster = true;
            return;
        }
        noCluster = false;
        await openNewPlan(studio, {
            kind: "training",
            method: record.spec.method,
            datasetId: record.source.id,
            learningDraft: record as unknown as LearningDraftForPlan,
        });
    }

    async function history() {
        const list = await studio.api<DraftEvent[]>(`${path}/events`);
        if (current()) events = list;
    }

    function download() {
        if (draft) studio.saveJson(draft.spec, `${draft.spec.name}.json`);
    }

    function openEnvironment(environmentId: string, name: string) {
        studio.openDetail({
            key: `environment:${environmentId}`,
            title: name || "Workflow environment",
            label: "Workflow environment",
            view: "environment",
            params: { id: environmentId },
        });
    }
</script>

{#snippet editButton()}
    <ActionButton variant="outline" action={edit}>Edit choices</ActionButton>
{/snippet}

{#if failure}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This learning draft could not be loaded.</Alert.Title>
        <Alert.Description>{failure}</Alert.Description>
    </Alert.Root>
{:else if !draft}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-5 w-20" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const d = draft}
    {@const data = d.source ?? null}
    {@const hasTrials = d.ready_for_setup && trialDigest === d.digest}
    <div class="flex flex-col gap-4">
        <div class="flex flex-wrap items-center gap-2">
            {#if data?.kind === "environments"}
                <Button
                    variant="link"
                    size="sm"
                    class="px-0"
                    onclick={() => openEnvironment(data.id, data.name)}
                >
                    Back to workflow
                </Button>
                <Button
                    variant="link"
                    size="sm"
                    class="px-0"
                    onclick={() => compareEnvironment(studio, data.id)}
                >
                    Compare models first
                </Button>
            {/if}
            <Badge variant="success">Saved draft</Badge>
            <Badge variant="secondary">Revision {d.revision}</Badge>
            <span class="text-xs text-muted-foreground">
                Saving the draft costs nothing.
            </span>
            {#if data?.evidence_kind}
                <StatusBadge status={data.evidence_kind} />
            {/if}
        </div>
        <dl class="grid gap-3 sm:grid-cols-3">
            <div class="flex flex-col gap-0.5 rounded-lg border p-3">
                <dt class="text-xs text-muted-foreground">Data</dt>
                <dd class="font-medium break-words">
                    {data?.name || "Not selected"}
                </dd>
                {#if data}
                    <dd class="text-xs text-muted-foreground">
                        {data.counts?.train ?? 0} train · {data.counts?.dev ??
                            0} dev · {data.counts?.test ?? 0} test
                    </dd>
                {/if}
            </div>
            <div class="flex flex-col gap-0.5 rounded-lg border p-3">
                <dt class="text-xs text-muted-foreground">Model & method</dt>
                <dd class="font-medium">{draftMethodName(d.spec.method)}</dd>
                <dd class="text-xs break-words text-muted-foreground">
                    {d.spec.model_choice || "No model selected"}
                </dd>
            </div>
            <div class="flex flex-col gap-0.5 rounded-lg border p-3">
                <dt class="text-xs text-muted-foreground">Training steps</dt>
                <dd class="font-medium">{d.spec.max_steps ?? "—"}</dd>
            </div>
        </dl>

        {#if data?.kind === "datasets"}
            {#key d.digest}
                <DraftDisclosure
                    title="Evaluate and compare"
                    bind:open={resultsOpen}
                >
                    {#if resultsOpen}
                        <DatasetBenchmarks
                            dataset={data}
                            verifyDraft={(version) => verifyDataset(d, version)}
                        />
                    {/if}
                </DraftDisclosure>
            {/key}
        {/if}

        {#if needsDataset(d) && studio.workspace?.workspace_role !== "viewer"}
            <section
                class="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-muted/30 p-3"
            >
                <div class="min-w-0 flex-1 basis-56">
                    <h3 class="text-sm font-medium">Add reviewed data</h3>
                    <p class="text-sm text-muted-foreground">
                        {#if d.spec.method === "dpo" || d.spec.method === "reward"}
                            Include a preferred and a rejected answer for each
                            input.
                        {:else}
                            Upload examples or select a saved dataset in Edit
                            choices.
                        {/if}
                    </p>
                </div>
                <ActionButton action={() => addExamples(d)}>
                    Add examples
                </ActionButton>
            </section>
        {/if}

        {#if d.ready_for_setup}
            {#key d.digest}
                <ImprovementPanel
                    draft={d}
                    onAvailable={(digest) => (trialDigest = digest)}
                />
            {/key}
        {/if}

        {#if hasTrials && runs && !runs.canStart && !runs.runs.length}
            <div class="flex flex-wrap gap-2">
                {@render editButton()}
                {#if !studio.managed.catalog?.available}
                    <Button variant="link" href={resolve("/(app)/deployment")}>
                        Set up managed compute
                    </Button>
                {/if}
            </div>
            {#if runs.blockers.length}
                <DraftDisclosure title="Managed training requirements">
                    <ul class="list-disc pl-4 text-sm text-muted-foreground">
                        {#each runs.blockers as blocker, index (index)}
                            <li>{blocker}</li>
                        {/each}
                    </ul>
                </DraftDisclosure>
            {/if}
        {:else if runs}
            <section class="flex flex-col gap-3" aria-labelledby="{d.id}-runs">
                <h3 id="{d.id}-runs" class="text-sm font-medium">
                    {hasTrials ? "Managed training runs" : "Training runs"}
                </h3>
                {#if runs.runs.length}
                    <Table.Root data-stacked>
                        <Table.Header>
                            <Table.Row>
                                <Table.Head>Run</Table.Head>
                                <Table.Head>Status</Table.Head>
                                <Table.Head>Draft revision</Table.Head>
                            </Table.Row>
                        </Table.Header>
                        <Table.Body>
                            {#each runs.runs as row (row.run.id)}
                                <Table.Row>
                                    <Table.Cell data-wide>
                                        <div class="flex flex-col items-start">
                                            <Button
                                                variant="link"
                                                class="h-auto px-0 font-mono"
                                                aria-label="Open run {short(
                                                    row.run.id,
                                                )}"
                                                onclick={() =>
                                                    openManagedRun(
                                                        studio,
                                                        row.run,
                                                    )}
                                            >
                                                {short(row.run.id)}
                                            </Button>
                                            <small
                                                class="text-xs text-muted-foreground"
                                            >
                                                {date(row.run.created_at)}
                                            </small>
                                        </div>
                                    </Table.Cell>
                                    <Table.Cell data-label="Status">
                                        <StatusBadge
                                            status={managedStatusLabel(row.run)}
                                            tone={managedStatusTone(row.run)}
                                        />
                                    </Table.Cell>
                                    <Table.Cell data-label="Draft revision">
                                        {row.revision}{row.earlier
                                            ? " · Earlier choices"
                                            : ""}
                                    </Table.Cell>
                                </Table.Row>
                            {/each}
                        </Table.Body>
                    </Table.Root>
                {:else}
                    <p class="text-sm text-muted-foreground">
                        No runs from this draft yet.
                    </p>
                {/if}
                {#if runs.truncated}
                    <p class="text-sm text-muted-foreground">
                        Latest 100 runs shown.
                    </p>
                {/if}
                {#if runs.blockers.length}
                    <Alert.Root role="note">
                        <InfoIcon />
                        <Alert.Title>Before a training run</Alert.Title>
                        <Alert.Description>
                            <ul class="list-disc pl-4">
                                {#each runs.blockers as blocker, index (index)}
                                    <li>{blocker}</li>
                                {/each}
                            </ul>
                        </Alert.Description>
                    </Alert.Root>
                {/if}
                <div class="flex flex-wrap gap-2">
                    <ActionButton disabled={!runs.canStart} action={startRun}>
                        Start training run
                    </ActionButton>
                    {@render editButton()}
                    {#if !studio.managed.catalog?.available}
                        <Button
                            variant="link"
                            href={resolve("/(app)/deployment")}
                        >
                            {studio.managed.catalog?.customer_setup_only
                                ? "Verify compute"
                                : "Set up compute"}
                        </Button>
                    {/if}
                </div>
            </section>
        {:else}
            <Alert.Root role="note">
                <InfoIcon />
                <Alert.Title>Could not load training availability.</Alert.Title>
                <Alert.Description>
                    <div class="flex flex-wrap gap-2 pt-1">
                        <ActionButton variant="outline" action={load}>
                            Retry
                        </ActionButton>
                        {@render editButton()}
                    </div>
                </Alert.Description>
            </Alert.Root>
        {/if}

        <div class="flex flex-col">
            <DraftDisclosure title="Advanced job plan">
                <div class="flex flex-col items-start gap-2">
                    {#if d.plan_id}
                        {@const planId = d.plan_id}
                        <Button
                            variant="outline"
                            onclick={() => openPlan(studio, { id: planId })}
                        >
                            Review job plan
                        </Button>
                    {:else}
                        <ActionButton
                            variant="outline"
                            disabled={!d.ready_for_setup}
                            action={connectCompute}
                        >
                            Connect compute
                        </ActionButton>
                        {#if !d.ready_for_setup && d.missing?.length}
                            <p class="text-sm text-muted-foreground">
                                {d.missing.join(" · ")}
                            </p>
                        {/if}
                    {/if}
                    {#if noCluster}
                        <Alert.Root role="note">
                            <InfoIcon />
                            <Alert.Title>Set up training compute</Alert.Title>
                            <Alert.Description>
                                <p>
                                    No training cluster is configured. Add a
                                    compute setup in Deployment to continue.
                                </p>
                                <Button
                                    variant="link"
                                    class="h-auto px-0"
                                    href={resolve("/(app)/deployment")}
                                >
                                    Open deployment
                                </Button>
                            </Alert.Description>
                        </Alert.Root>
                    {/if}
                </div>
            </DraftDisclosure>
            {#if data}
                <DraftDisclosure title="Data version and approvals">
                    <div class="flex flex-col gap-3">
                        <KeyValues>
                            <KeyValue label="Version">
                                <span class="font-mono text-xs break-all">
                                    {data.id}
                                </span>
                            </KeyValue>
                            <KeyValue label="Training file" value={data.file} />
                            <KeyValue label="File SHA-256">
                                <span class="font-mono text-xs break-all">
                                    {data.sha256}
                                </span>
                            </KeyValue>
                            <KeyValue
                                label="Project"
                                value={data.policies?.[0]?.project}
                            />
                        </KeyValues>
                        <p class="text-sm text-muted-foreground">
                            Each run keeps its reviewed data version. Source
                            permissions are checked again before training and
                            inference.
                        </p>
                        <RawDetails
                            value={data}
                            title="Recorded data approvals"
                        />
                    </div>
                </DraftDisclosure>
            {/if}
            <DraftDisclosure title="CLI commands">
                <CodeBlock code={draftCommands(d)} />
            </DraftDisclosure>
        </div>

        <div class="flex flex-wrap gap-2">
            <ActionButton variant="ghost" action={history}>
                Revision history
            </ActionButton>
            <Button variant="ghost" onclick={download}>Download choices</Button>
        </div>
        <div aria-live="polite" class="flex flex-col gap-2 empty:hidden">
            {#if events}
                <h3 class="text-sm font-medium">Draft history</h3>
                <ul class="flex flex-col divide-y rounded-lg border">
                    {#each events as event, index (index)}
                        {@const link = draftEventLink(event)}
                        <li
                            class="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm"
                        >
                            <span class="flex flex-col">
                                <span>
                                    {labelStatus(event.action)} · {timestamp(
                                        event.at,
                                    )}
                                </span>
                                <small class="text-xs text-muted-foreground">
                                    {event.actor}
                                </small>
                            </span>
                            {#if link.kind === "run"}
                                {@const runId = link.id}
                                <Button
                                    variant="link"
                                    size="sm"
                                    class="h-auto px-0"
                                    onclick={() =>
                                        openManagedRun(studio, { id: runId })}
                                >
                                    Open run
                                </Button>
                            {:else}
                                <span class="text-muted-foreground">
                                    {link.text}
                                </span>
                            {/if}
                        </li>
                    {/each}
                </ul>
            {/if}
        </div>
    </div>
{/if}
