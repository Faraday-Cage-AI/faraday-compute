<!--
    @component
    Where a trace is used: the environments, learning drafts and job plans linked to it,
    with the action to withdraw it. When the inventory cannot be read, withdrawing stays
    available.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { openEnvironment } from "#lib/features/environments/open.ts";
    import { openPlan } from "#lib/features/plans/open.ts";
    import {
        openLearningDraft,
        openManagedRun,
    } from "#lib/features/training/open.ts";
    import { labelStatus, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { openTrace } from "../open.ts";
    import { revokeTrace } from "./revoke-form.ts";
    import {
        errorMessage,
        readGuard,
        readTrace,
        traceAvailable,
        traceTitle,
    } from "./trace.ts";
    import type { TraceDetail, TraceImpact } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const id = $derived(detail.params?.id ?? "");

    let record = $state<TraceDetail | null>(null);
    let impact = $state<TraceImpact | null>(null);
    let inventoryError = $state("");
    let error = $state("");
    let mounted = true;
    let reportEpoch = -1;
    const decision = $derived(impact?.decisions.at(-1));

    function download() {
        // Opening and canceling a form advances the view generation. The
        // displayed snapshot still belongs to the same connection and detail.
        if (
            !mounted ||
            !impact ||
            impact.trace_id !== id ||
            studio.epoch !== reportEpoch ||
            studio.detail?.key !== detail.key
        )
            return;
        studio.saveBlob(
            new Blob([JSON.stringify(impact, null, 2)], {
                type: "application/json",
            }),
            "trace-use-" + id + ".json",
        );
    }

    interface Row {
        id: string;
        name: string;
        detail: string;
        open: () => void;
    }

    const sections = $derived<{ title: string; rows: Row[] }[]>(
        impact
            ? [
                  {
                      title: "Workflow environments",
                      rows: impact.environments.map((item) => ({
                          id: item.id,
                          name: item.name,
                          detail: item.source_eligibility?.usable
                              ? "Current source approval"
                              : "Source use blocked",
                          open: () =>
                              openEnvironment(studio, {
                                  id: item.id,
                                  name: item.name,
                              }),
                      })),
                  },
                  {
                      title: "Learning drafts",
                      rows: impact.learning_drafts.map((item) => ({
                          id: item.id,
                          name: item.name,
                          detail: `Revision ${item.revision}`,
                          open: () =>
                              openLearningDraft(studio, {
                                  id: item.id,
                                  name: item.name,
                              }),
                      })),
                  },
                  {
                      title: "Compute job plans",
                      rows: impact.job_plans.map((item) => ({
                          id: item.id,
                          name: item.name,
                          detail: `${labelStatus(item.status)}${item.requires_run_review ? " · inspect running work and outputs" : " · next approval and submission will check source permission"}`,
                          open: () =>
                              openPlan(studio, {
                                  id: item.id,
                                  spec: { name: item.name },
                              }),
                      })),
                  },
              ]
            : [],
    );

    async function load() {
        const current = readGuard(studio, detail.key, () => mounted);
        const trace = await readTrace(studio, id);
        if (trace.id !== id)
            throw new Error("Refresh this trace before reviewing it.");
        let inventory: TraceImpact | null = null;
        let failure = "";
        try {
            const report = await studio.api<TraceImpact>(
                `/v1/traces/${encodeURIComponent(id)}/impact`,
            );
            if (
                report.trace_id !== id ||
                !Array.isArray(report.managed_runs) ||
                !Array.isArray(report.download_authorizations) ||
                !Array.isArray(report.decisions) ||
                !Array.isArray(report.exports)
            )
                throw new Error(
                    "Refresh to load the current report for this trace.",
                );
            inventory = report;
        } catch (reason) {
            failure = errorMessage(reason);
        }
        if (!current()) return;
        record = trace;
        studio.selected = { type: "trace", id, record: trace };
        reportEpoch = studio.epoch;
        impact = inventory;
        inventoryError = failure;
        if (failure)
            studio.retitleDetail(
                detail.key,
                "Review source permission",
                "Inventory unavailable",
            );
        else
            studio.retitleDetail(
                detail.key,
                "Where this trace is used",
                "Source permissions",
            );
    }

    function back() {
        if (record)
            openTrace(studio, { id: record.id, title: traceTitle(record) });
    }

    function withdraw() {
        if (record) revokeTrace(studio, record);
    }

    onMount(() => {
        const current = readGuard(studio, detail.key, () => mounted);
        load().catch((reason: unknown) => {
            if (current()) error = errorMessage(reason);
        });
        return () => {
            mounted = false;
        };
    });
</script>

{#snippet actions(refresh: string)}
    <div class="flex flex-wrap gap-2">
        <Button variant="outline" onclick={back}>Back to trace</Button>
        {#if record && traceAvailable(record.status)}
            <Button variant="destructive" onclick={withdraw}>
                Withdraw trace
            </Button>
        {/if}
        <ActionButton variant="ghost" action={load}>{refresh}</ActionButton>
    </div>
{/snippet}

{#if error}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This trace could not be loaded.</Alert.Title>
        <Alert.Description>{error}</Alert.Description>
    </Alert.Root>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-1/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else if !impact}
    <div class="flex flex-col gap-4">
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Description>
                Affected work could not be listed. {inventoryError}
            </Alert.Description>
        </Alert.Root>
        <p class="text-sm">
            You can still withdraw this trace. Check existing work and copies
            separately.
        </p>
        {@render actions("Retry inventory")}
    </div>
{:else}
    <div class="flex flex-col gap-5">
        <div class="flex flex-wrap items-center justify-between gap-2">
            <StatusBadge status={impact.trace_status} />
            <Button variant="outline" size="sm" onclick={download}>
                Download report
            </Button>
        </div>
        <div
            class="grid gap-1 text-xs [overflow-wrap:anywhere] text-muted-foreground"
        >
            {#if decision}
                <p>{decision.actor} · {timestamp(decision.at)}</p>
            {/if}
            <p>Trace expiry · {timestamp(impact.expires_at)}</p>
        </div>
        <p class="text-sm">
            {impact.source_usable
                ? "Withdrawing this trace will block new use of the linked work below."
                : "This trace is not eligible for new managed use."}
        </p>
        <ul class="flex flex-wrap gap-x-4 gap-y-1 text-sm">
            {#each [[impact.environments.length, "environment"], [impact.learning_drafts.length, "draft"], [impact.job_plans.length, "plan"]] as [count, label] (label)}
                <li class="whitespace-nowrap">
                    <strong>{count}</strong>
                    {label}{count === 1 ? "" : "s"}
                </li>
            {/each}
        </ul>
        {#if impact.truncated || impact.errors.length}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Description>
                    This inventory is incomplete. Some records could not be
                    inspected or exceed the listing limit. Ask the operator to
                    review storage.
                </Alert.Description>
            </Alert.Root>
        {/if}
        {#each [true, false] as active (active)}
            {@const runs = impact.managed_runs.filter(
                (run) => run.requires_review === active,
            )}
            {#if runs.length}
                <section
                    class="grid min-w-0 gap-2"
                    aria-label={active ? "Active runs" : "Past runs"}
                >
                    <h3 class="text-sm font-medium">
                        {active
                            ? "Runs to review (" + runs.length + ")"
                            : "Past runs (" + runs.length + ")"}
                    </h3>
                    {#each runs as run (run.id)}
                        <div
                            class="flex min-w-0 items-center justify-between gap-3 rounded-md border p-3 text-sm"
                        >
                            <div class="min-w-0 [overflow-wrap:anywhere]">
                                <p class="font-medium">
                                    {run.name} · {labelStatus(run.phase)}
                                </p>

                                {#if run.submitted_by}
                                    <p class="text-xs text-muted-foreground">
                                        Started by {run.submitted_by}
                                    </p>
                                {/if}
                                {#if run.endpoint}
                                    <p class="text-xs">
                                        {run.endpoint} · {run.endpoint_enabled
                                            ? "Enabled"
                                            : "Disabled"}
                                    </p>
                                {/if}
                                {#if run.checkpoint_sha256}
                                    <p class="text-xs text-muted-foreground">
                                        Checkpoint <code>
                                            {run.checkpoint_sha256.slice(0, 12)}
                                        </code>
                                    </p>
                                {/if}
                            </div>
                            <Button
                                variant="outline"
                                size="sm"
                                aria-label={"Open run " + run.name}
                                onclick={() =>
                                    openManagedRun(studio, { id: run.id })}
                            >
                                Open run
                            </Button>
                        </div>
                    {/each}
                </section>
            {/if}
        {/each}
        {#if impact.download_authorizations.length}
            <Collapsible.Root>
                <Collapsible.Trigger
                    class={cn(
                        buttonVariants({ variant: "outline", size: "sm" }),
                        "group/files",
                    )}
                >
                    <ChevronRightIcon
                        data-icon="inline-start"
                        class="transition-transform group-data-[state=open]/files:rotate-90"
                    />
                    File authorizations ({impact.download_authorizations
                        .length})
                </Collapsible.Trigger>
                <Collapsible.Content class="grid gap-2 pt-2 text-sm">
                    <p>
                        Check with these operators about external copies.
                        Authorization alone cannot confirm delivery or deletion.
                    </p>
                    <ul class="grid gap-2 [overflow-wrap:anywhere]">
                        {#each impact.download_authorizations as file, index (index)}
                            <li>
                                <p class="font-medium">{file.filename}</p>
                                <p class="text-xs text-muted-foreground">
                                    {file.actor} · {timestamp(
                                        file.authorized_at,
                                    )}
                                </p>
                            </li>
                        {/each}
                    </ul>
                </Collapsible.Content>
            </Collapsible.Root>
        {/if}
        {#each sections as section (section.title)}
            <section class="flex flex-col gap-2">
                <h3 class="text-sm font-medium">{section.title}</h3>
                {#if section.rows.length}
                    <ul class="flex flex-col gap-1">
                        {#each section.rows as row (row.id)}
                            <li
                                class="flex items-center justify-between gap-2 rounded-md border p-2"
                            >
                                <div class="flex min-w-0 flex-col">
                                    <strong class="text-sm">{row.name}</strong>
                                    <small
                                        class="text-xs text-muted-foreground"
                                    >
                                        {row.detail}
                                    </small>
                                </div>
                                <Button
                                    variant="link"
                                    size="sm"
                                    aria-label="Open {row.name}"
                                    onclick={row.open}
                                >
                                    Open
                                </Button>
                            </li>
                        {/each}
                    </ul>
                {:else}
                    <p class="text-sm text-muted-foreground">
                        None found in this inventory.
                    </p>
                {/if}
            </section>
        {/each}
        <p class="rounded-md bg-muted p-3 text-sm">{impact.boundary}</p>
        {#if impact.export_ids.length}
            <Collapsible.Root>
                <Collapsible.Trigger
                    class={cn(
                        buttonVariants({ variant: "ghost", size: "sm" }),
                        "group/exports -ml-2.5",
                    )}
                >
                    <ChevronRightIcon
                        data-icon="inline-start"
                        class="transition-transform group-data-[state=open]/exports:rotate-90"
                    />
                    {impact.export_ids.length}
                    {impact.export_ids.length === 1
                        ? "export receipt"
                        : "export receipts"}
                </Collapsible.Trigger>
                <Collapsible.Content class="flex flex-col gap-1">
                    {#each impact.export_ids as key (key)}
                        {@const receipt = impact.exports.find(
                            (item) => item.id === key,
                        )}
                        <p class="font-mono text-xs break-all">{key}</p>
                        {#if receipt}
                            <p
                                class="text-xs [overflow-wrap:anywhere] text-muted-foreground"
                            >
                                {receipt.created_by ?? "Unknown operator"} · {timestamp(
                                    receipt.created_at,
                                )}
                            </p>
                        {/if}
                    {/each}
                    <p class="text-xs text-muted-foreground">
                        A receipt does not prove that a download completed or
                        that an external copy was removed.
                    </p>
                </Collapsible.Content>
            </Collapsible.Root>
        {/if}
        {@render actions("Refresh inventory")}
        <p class="text-xs text-muted-foreground">
            Checked {timestamp(impact.checked_at)}. Earlier downloads may be
            missing.
        </p>
    </div>
{/if}
