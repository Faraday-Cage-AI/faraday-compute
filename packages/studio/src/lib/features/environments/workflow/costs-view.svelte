<!--
    @component
    A comparison run's cost plan: planning estimates per model at low, expected and peak
    monthly volume, the inputs still missing, and forms for volumes and per-model costs.
    It reads saved evidence only; saving never dispatches models or changes budgets.
    Totals stay hidden while charges or source evidence changed since the last save.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import DraftDisclosure from "#lib/features/training/draft-disclosure.svelte";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openEnvironmentReport } from "../open.ts";
    import { openCostVolumes, openModelCosts } from "./cost-forms.ts";
    import {
        costInputTitles,
        costScenarioNames,
        costVolumes,
        observedCosts,
        downloadCostPlan,
        loadCostPlan,
        saveCostPlan,
        workflowCostMoney,
        type CostPlanHandle,
    } from "./costs.ts";
    import type { CostPlan } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const epoch = studio.epoch;
    const runId = $derived(detail.params?.id ?? "");

    let plan = $state<CostPlan | null>(null);
    let failed = $state(false);
    let reads = 0;
    let disposed = false;

    const open = () =>
        !disposed &&
        studio.connected &&
        studio.epoch === epoch &&
        studio.detail?.key === detail.key;

    const handle: CostPlanHandle = {
        get runId() {
            return runId;
        },
        get data() {
            return plan as CostPlan;
        },
        current: () => open() && plan !== null,
        apply(data) {
            plan = data;
        },
    };

    async function load() {
        const read = ++reads;
        const generation = studio.viewGeneration;
        const current = () =>
            read === reads && open() && studio.viewGeneration === generation;
        failed = false;
        plan = null;
        try {
            const data = await loadCostPlan(studio, runId);
            if (current()) plan = data;
        } catch {
            if (current()) failed = true;
        }
    }

    onMount(() => {
        void load();
        return () => {
            disposed = true;
            reads++;
        };
    });
</script>

{#snippet back()}
    <Button
        variant="ghost"
        size="sm"
        onclick={() => openEnvironmentReport(studio, runId)}
    >
        Back to comparison
    </Button>
{/snippet}

{#if failed}
    <div class="flex flex-col items-start gap-3">
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Description>
                Cost details could not be loaded.
            </Alert.Description>
        </Alert.Root>
        <div class="flex flex-wrap gap-2">
            <ActionButton variant="outline" action={load}>
                Try again
            </ActionButton>
            {@render back()}
        </div>
    </div>
{:else if !plan}
    <div class="flex flex-col gap-2" aria-busy="true">
        <p class="text-sm text-muted-foreground" role="status">
            Loading cost plan…
        </p>
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const data = plan}
    {@const active = data.basis.active}
    {@const titles = costInputTitles(data)}
    <div class="flex flex-col gap-4">
        <div class="flex flex-wrap gap-2">{@render back()}</div>
        <p class="text-xs text-muted-foreground">
            Planning estimates · {data.basis.evidence_kind} · {data.basis
                .partition} partition
        </p>
        {#if data.stale}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Description>
                    Charges or source evidence changed. Totals are hidden until
                    you review and save the current basis.
                </Alert.Description>
            </Alert.Root>
        {/if}
        {#if active}
            <p class="text-sm text-muted-foreground">
                Let the comparison finish before saving a cost plan.
            </p>
        {/if}
        <div class="flex flex-wrap gap-2">
            <Button
                variant="outline"
                size="sm"
                disabled={active}
                onclick={() => openCostVolumes(studio, handle)}
            >
                Edit volumes
            </Button>
            <ActionButton variant="outline" size="sm" action={load}>
                Refresh
            </ActionButton>
            {#if data.stale && !active}
                <ActionButton
                    size="sm"
                    action={() => saveCostPlan(studio, handle, data.spec)}
                >
                    Use current charges
                </ActionButton>
            {/if}
            {#if data.record}
                <ActionButton
                    variant="outline"
                    size="sm"
                    action={() => downloadCostPlan(studio, handle, false)}
                >
                    Download cost plan
                </ActionButton>
                <ActionButton
                    variant="outline"
                    size="sm"
                    action={() => downloadCostPlan(studio, handle, true)}
                >
                    Download history
                </ActionButton>
            {/if}
        </div>
        <p class="text-xs text-muted-foreground">{costVolumes(data)}</p>
        {#each data.projection.rows as row (row.endpoint)}
            {@const observed = data.basis.models.find(
                (m) => m.endpoint === row.endpoint,
            )}
            {@const entered = data.spec.models.find(
                (m) => m.endpoint === row.endpoint,
            )}
            <section
                class="flex flex-col gap-2 rounded-md border p-3"
                aria-label={modelLabel(row.endpoint)}
            >
                <div class="flex items-center justify-between gap-2">
                    <h3 class="font-medium break-words">
                        {modelLabel(row.endpoint)}
                    </h3>
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={active}
                        aria-label="Edit costs {modelLabel(row.endpoint)}"
                        onclick={() =>
                            openModelCosts(studio, handle, row.endpoint)}
                    >
                        Edit costs
                    </Button>
                </div>
                {#if observed}
                    <p class="text-xs text-muted-foreground">
                        {observedCosts(observed, row.inference_billing)}
                    </p>
                {/if}
                <Table.Root>
                    <Table.Header>
                        <Table.Row>
                            <Table.Head>Monthly volume</Table.Head>
                            <Table.Head>Projected cost</Table.Head>
                            <Table.Head>Cost / passing task</Table.Head>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {#each row.scenarios as scenario (scenario.name)}
                            <Table.Row>
                                <Table.Cell>
                                    <div class="flex flex-col">
                                        <span>
                                            {costScenarioNames[scenario.name]}
                                        </span>
                                        <small
                                            class="text-xs text-muted-foreground"
                                        >
                                            {Number(
                                                scenario.monthly_attempts,
                                            ).toLocaleString()} attempts
                                        </small>
                                    </div>
                                </Table.Cell>
                                <Table.Cell>
                                    <div class="flex flex-col">
                                        <strong class="font-medium">
                                            {workflowCostMoney(
                                                scenario.monthly_usd,
                                            )}
                                        </strong>
                                        {#if scenario.monthly_usd === null && scenario.entered_monthly_subtotal_usd !== null}
                                            <small
                                                class="text-xs text-muted-foreground"
                                            >
                                                {workflowCostMoney(
                                                    scenario.entered_monthly_subtotal_usd,
                                                )} entered so far
                                            </small>
                                        {/if}
                                    </div>
                                </Table.Cell>
                                <Table.Cell>
                                    {row.no_passing_trials
                                        ? "No passing trials"
                                        : workflowCostMoney(
                                              scenario.usd_per_passing_task,
                                          )}
                                </Table.Cell>
                            </Table.Row>
                        {/each}
                    </Table.Body>
                </Table.Root>
                {#if row.missing.length}
                    <DraftDisclosure
                        title="{row.missing.length} missing {row.missing
                            .length === 1
                            ? 'input'
                            : 'inputs'}"
                    >
                        <p class="text-sm">
                            {row.missing
                                .map((key) => titles[key] || key)
                                .join(" · ")}
                        </p>
                    </DraftDisclosure>
                {/if}
                {#if entered?.reference}
                    <p class="text-xs text-muted-foreground">
                        Price date {entered.price_date} · {entered.reference}
                    </p>
                {/if}
            </section>
        {/each}
        <DraftDisclosure title="Assumptions and breakdown">
            <div class="flex flex-col gap-2 text-sm">
                <p>
                    Monthly projections apply this run’s pass rate and average
                    measured request charges to the selected volumes. Warm-up
                    charges remain in the run report but are excluded from the
                    projected per-task rate. Repeated trials do not add
                    independent examples.
                </p>
                <p>
                    Setup costs cover training and data preparation over the
                    selected horizon. Hosting includes idle capacity; storage
                    and platform fees are monthly. Review, tools, network,
                    scoring, retries and fallback are per attempted task. Enter
                    only incremental costs: use zero for a cost already included
                    elsewhere and explain that allocation in the reference.
                    Requests can be included in hosting to avoid counting the
                    same compute twice.
                </p>
                <p>
                    These assumptions do not prove capacity, cache behavior,
                    production quality or a provider advantage. Prices and
                    charges are operator-recorded, not provider-verified. No
                    model is selected or deployed.
                </p>
                <RawDetails
                    value={data.projection}
                    title="Monthly calculation"
                />
            </div>
        </DraftDisclosure>
        {#if data.record}
            <RawDetails
                value={data.record}
                title="Saved assumptions and charge snapshot"
            />
        {/if}
    </div>
{/if}
