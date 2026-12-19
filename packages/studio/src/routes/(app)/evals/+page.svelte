<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import FilterInput from "#lib/components/studio/filter-input.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import * as Tabs from "#lib/components/ui/tabs/index.js";
    import { startModelComparison } from "#lib/features/environments/open.ts";
    import { selectEvaluationTab } from "#lib/features/environments/list/actions.ts";
    import ComparisonTable from "#lib/features/environments/list/comparison-table.svelte";
    import {
        evaluationTabs,
        matchingWorkflowReports,
    } from "#lib/features/environments/list/list.ts";
    import { artifactsOf } from "#lib/features/data/logic.ts";
    import DatasetResults from "#lib/features/evaluations/dataset-results.svelte";
    import LoadPanel from "#lib/features/evaluations/load-panel.svelte";
    import QualityCostPanel from "#lib/features/evaluations/quality-cost-panel.svelte";
    import UploadTrainer from "#lib/features/data/upload-trainer.svelte";
    import { openReleaseCheck } from "#lib/features/evaluations/release-check.ts";
    import ReportTable from "#lib/features/evaluations/report-table.svelte";
    import { openNewPlan } from "#lib/features/plans/new-plan.ts";
    import { plansOf } from "#lib/features/plans/plan-fields.ts";
    import PlanTable from "#lib/features/plans/plan-table.svelte";
    import { openCompareHelp } from "#lib/features/reviews/open.ts";
    import { filtered } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    let uploading = $state(false);
    let generate = $state(false);

    const tab = $derived(
        evaluationTabs.find(
            (value) => value === studio.consoleLists.evals.tab,
        ) ?? "workflows",
    );
    const datasets = $derived(artifactsOf(studio.workspace, "datasets"));
    const evaluationPlans = $derived(plansOf(studio.plans, "evaluation"));
    const workflowReports = $derived(
        matchingWorkflowReports(
            studio.environmentReports,
            studio.environments,
            studio.filter,
            "",
            modelLabel,
        ),
    );
    const modelReports = $derived(
        filtered(
            studio.reports,
            (r) =>
                `${r.id ?? ""} ${Object.keys(r.targets ?? {}).join(" ")} ${r.evidence_kind ?? ""}`,
            studio.filter,
        ),
    );
    const plans = $derived(
        filtered(
            evaluationPlans,
            (p) =>
                `${p.spec.name} ${p.id} ${p.status} ${String(p.spec.model ?? "")}`,
            studio.filter,
        ),
    );
</script>

{#snippet prepareData()}
    <Button variant="outline" onclick={() => (uploading = true)}>
        Upload and train
    </Button>
    <Button
        variant="outline"
        disabled={studio.workspace?.workspace_role === "viewer"}
        onclick={() => {
            generate = true;
            uploading = true;
        }}
    >
        Generate data
    </Button>
{/snippet}
{#snippet actions()}
    <McpLauncher quiet goal="compare" />
    {#if tab !== "workflows" || studio.environmentReports.length}
        {@render prepareData()}
    {/if}
    {#if tab === "plans"}
        <ActionButton
            action={() => openNewPlan(studio, { kind: "evaluation" })}
        >
            <PlusIcon data-icon="inline-start" />
            New evaluation
        </ActionButton>
    {:else if tab === "models"}
        <Button onclick={() => openCompareHelp(studio)}>Compare models</Button>
    {:else if tab === "workflows"}
        <ActionButton action={() => startModelComparison(studio)}>
            <PlusIcon data-icon="inline-start" />
            New comparison
        </ActionButton>
    {/if}
{/snippet}

{#snippet list()}
    <Card.Root
        size="sm"
        class={tab === "workflows" && !studio.environmentReports.length
            ? "ring-0"
            : undefined}
    >
        <Card.Content>
            {#if tab === "workflows"}
                <ComparisonTable
                    {prepareData}
                    reports={workflowReports}
                    total={studio.environmentReports.length}
                    environments={studio.environments}
                />
            {:else if tab === "plans"}
                <PlanTable {plans} createKind="evaluation" />
            {:else if modelReports.length || !studio.reports.length}
                <ReportTable reports={modelReports} />
            {:else}
                <EmptyState
                    title="No matching comparisons"
                    description="Try a different filter."
                />
            {/if}
        </Card.Content>
    </Card.Root>
{/snippet}

{#if uploading}
    <h1 class="sr-only">Evaluations</h1>
    {#key studio.epoch}
        <UploadTrainer
            {generate}
            close={() => {
                uploading = false;
                generate = false;
            }}
        />
    {/key}
{/if}
<div class={uploading ? "hidden" : "flex flex-col gap-4"}>
    <PageHeading title="Evaluations" {actions} />

    <Tabs.Root
        bind:value={() => tab, (value) => selectEvaluationTab(studio, value)}
        class="gap-3"
    >
        <div
            class="@container flex flex-wrap items-center justify-between gap-3 border-b"
        >
            <Tabs.List
                variant="line"
                aria-label="Evaluation views"
                class="@max-[61rem]:w-full"
            >
                <Tabs.Trigger value="workflows">
                    <span class="@max-[44rem]:sr-only">Workflow runs</span><span
                        aria-hidden="true"
                        class="@min-[44rem]:hidden"
                    >
                        Workflows
                    </span>
                    <Badge variant="secondary" class="@max-[30rem]:sr-only">
                        {studio.environmentReports.length}
                    </Badge>
                </Tabs.Trigger>
                <Tabs.Trigger value="datasets">
                    Datasets
                    <Badge variant="secondary" class="@max-[30rem]:sr-only">
                        {datasets.length}
                    </Badge>
                </Tabs.Trigger>
                <Tabs.Trigger value="models">
                    <span class="@max-[44rem]:sr-only">
                        Model comparisons
                    </span><span aria-hidden="true" class="@min-[44rem]:hidden">
                        Models
                    </span>
                    <Badge variant="secondary" class="@max-[30rem]:sr-only">
                        {studio.reports.length}
                    </Badge>
                </Tabs.Trigger>
                <Tabs.Trigger value="plans">
                    <span class="@max-[44rem]:sr-only">Job plans</span><span
                        aria-hidden="true"
                        class="@min-[44rem]:hidden"
                    >
                        Plans
                    </span>
                    <Badge variant="secondary" class="@max-[30rem]:sr-only">
                        {evaluationPlans.length}
                    </Badge>
                </Tabs.Trigger>
            </Tabs.List>
            <div class="w-full pb-2 @min-[61rem]:w-64 @min-[61rem]:pb-0">
                <FilterInput
                    placeholder={tab === "plans"
                        ? "Search plans"
                        : tab === "datasets"
                          ? "Search datasets"
                          : "Search comparisons"}
                />
            </div>
        </div>
        <Tabs.Content value="workflows">
            {#if tab === "workflows"}{@render list()}{/if}
        </Tabs.Content>
        <Tabs.Content value="datasets">
            {#if tab === "datasets" && studio.connected}
                {#key studio.epoch}
                    <DatasetResults {datasets} />
                {/key}
            {/if}
        </Tabs.Content>
        <Tabs.Content value="models">
            {#if tab === "models"}{@render list()}{/if}
        </Tabs.Content>
        <Tabs.Content value="plans">
            {#if tab === "plans"}{@render list()}{/if}
        </Tabs.Content>
    </Tabs.Root>

    <Collapsible.Root class="border-t pt-3">
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/tools -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/tools:rotate-90"
            />
            Quality, cost and load tests
        </Collapsible.Trigger>
        <Collapsible.Content class="flex flex-col gap-4 pt-3">
            <QualityCostPanel />
            <LoadPanel />
            <div>
                <Button
                    variant="outline"
                    onclick={() => openReleaseCheck(studio)}
                >
                    Release check
                </Button>
            </div>
        </Collapsible.Content>
    </Collapsible.Root>
</div>
