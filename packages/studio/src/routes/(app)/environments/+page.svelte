<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import ChevronDownIcon from "@lucide/svelte/icons/chevron-down";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import FilterInput from "#lib/components/studio/filter-input.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import * as DropdownMenu from "#lib/components/ui/dropdown-menu/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import * as Tabs from "#lib/components/ui/tabs/index.js";
    import { startModelComparison } from "#lib/features/environments/open.ts";
    import {
        clearEnvironmentFilters,
        downloadEnvironmentTemplate,
        openEnvironmentCli,
        openEnvironmentImport,
        selectEnvironmentTab,
        tryExampleEnvironment,
    } from "#lib/features/environments/list/actions.ts";
    import ComparisonTable from "#lib/features/environments/list/comparison-table.svelte";
    import CompanyExample from "#lib/features/environments/list/company-example.svelte";
    import EnvironmentTable from "#lib/features/environments/list/environment-table.svelte";
    import {
        listSummary,
        matchingEnvironments,
        matchingWorkflowReports,
        originFilters,
        statusFilters,
    } from "#lib/features/environments/list/list.ts";
    import { openSampleOrders } from "#lib/features/environments/workflow/sample-orders.ts";
    import WorkerCard from "#lib/features/environments/list/worker-card.svelte";
    import { planTraceEnvironment } from "#lib/features/traces/open.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const filterId = $props.id();

    const view = $derived(studio.consoleLists.environments);
    const comparisons = $derived(view.tab === "comparisons");
    const environments = $derived(studio.environments);
    const environmentCount = $derived(environments.items.length);
    const reportCount = $derived(studio.environmentReports.length);
    const items = $derived(
        matchingEnvironments(environments, studio.filter, view.origin),
    );
    const reports = $derived(
        matchingWorkflowReports(
            studio.environmentReports,
            environments,
            studio.filter,
            view.status,
            modelLabel,
        ),
    );
    const summary = $derived(
        comparisons
            ? {
                  text: listSummary(
                      reports.length,
                      reportCount,
                      "comparison",
                      Boolean(studio.filter || view.status),
                  ),
                  active: Boolean(studio.filter || view.status),
              }
            : {
                  text: listSummary(
                      items.length,
                      environmentCount,
                      "environment",
                      Boolean(studio.filter || view.origin),
                  ),
                  active: Boolean(studio.filter || view.origin),
              },
    );
    let importingExample = $state(false);
    async function importExample() {
        if (importingExample || !studio.requireConnection()) return;
        importingExample = true;
        const epoch = studio.epoch;
        try {
            await openSampleOrders(studio);
        } catch (error) {
            if (studio.epoch === epoch)
                studio.notify(
                    error instanceof Error ? error.message : String(error),
                    true,
                );
        } finally {
            importingExample = false;
        }
    }
    const truncated = $derived(Boolean(environments.truncated));
</script>

{#snippet actions()}
    {#if comparisons}
        <ActionButton action={() => startModelComparison(studio)}>
            <PlusIcon data-icon="inline-start" />
            New comparison
        </ActionButton>
    {:else}
        <DropdownMenu.Root>
            <DropdownMenu.Trigger
                class={buttonVariants({ variant: "outline" })}
            >
                Import
                <ChevronDownIcon data-icon="inline-end" />
            </DropdownMenu.Trigger>
            <DropdownMenu.Content align="end">
                <DropdownMenu.Item
                    onSelect={() => openEnvironmentImport(studio)}
                >
                    Import JSONL
                </DropdownMenu.Item>
                <DropdownMenu.Item
                    onSelect={() =>
                        studio.requireConnection() &&
                        tryExampleEnvironment(studio).catch((error) =>
                            studio.notify(
                                error instanceof Error
                                    ? error.message
                                    : String(error),
                                true,
                            ),
                        )}
                >
                    Try an example
                </DropdownMenu.Item>
                <DropdownMenu.Item
                    onSelect={() =>
                        studio.requireConnection() &&
                        downloadEnvironmentTemplate(studio).catch((error) =>
                            studio.notify(
                                error instanceof Error
                                    ? error.message
                                    : String(error),
                                true,
                            ),
                        )}
                >
                    Get example JSONL
                </DropdownMenu.Item>
                {#if studio.connected && studio.managed.catalog?.available && studio.managed.catalog.project && studio.managed.catalog.training_options?.some((option) => option.method === "sft_env" && option.models.length)}
                    <DropdownMenu.Item
                        onSelect={importExample}
                        disabled={importingExample}
                    >
                        Import example · 160 synthetic orders
                    </DropdownMenu.Item>
                {/if}
            </DropdownMenu.Content>
        </DropdownMenu.Root>
        <ActionButton action={() => planTraceEnvironment(studio)}>
            <PlusIcon data-icon="inline-start" />
            Use reviewed traces
        </ActionButton>
    {/if}
{/snippet}

{#snippet list()}
    <Card.Root
        size="sm"
        class={(comparisons ? reportCount : environmentCount)
            ? undefined
            : "ring-0"}
    >
        <Card.Content>
            {#if comparisons}
                <ComparisonTable {reports} total={reportCount} {environments} />
            {:else}
                <EnvironmentTable {items} total={environmentCount} />
            {/if}
        </Card.Content>
    </Card.Root>
{/snippet}

<div class="flex flex-col gap-4">
    <PageHeading title="Environments" {actions} />

    {#if !comparisons && studio.connected}
        <CompanyExample />
    {/if}

    {#if environments.errors.length}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>
                Some environments failed integrity checks and are unavailable.
            </Alert.Title>
        </Alert.Root>
    {/if}
    {#if truncated}
        <p class="text-sm text-muted-foreground">
            Showing the first 200 packages. Use the CLI to inspect more
            versions.
        </p>
    {/if}

    <Tabs.Root
        bind:value={
            () => view.tab, (value) => selectEnvironmentTab(studio, value)
        }
        class="gap-3"
    >
        <div
            class="flex flex-wrap items-center justify-between gap-3 border-b max-sm:pb-2"
        >
            <Tabs.List variant="line" aria-label="Environment views">
                <Tabs.Trigger value="environments">
                    Environments
                    <Badge variant="secondary">{environmentCount}</Badge>
                </Tabs.Trigger>
                <Tabs.Trigger value="comparisons">
                    Comparisons
                    <Badge variant="secondary">{reportCount}</Badge>
                </Tabs.Trigger>
            </Tabs.List>
            <div class="flex w-full flex-wrap gap-2 sm:w-auto">
                <div class="min-w-0 flex-1 sm:w-64 sm:flex-none">
                    <FilterInput
                        placeholder={comparisons
                            ? "Search comparisons"
                            : "Search environments"}
                    />
                </div>
                {#if comparisons}
                    <label class="sr-only" for={filterId}>
                        Filter by comparison status
                    </label>
                    <NativeSelect.Root
                        id={filterId}
                        class="w-full sm:w-44"
                        bind:value={studio.consoleLists.environments.status}
                    >
                        {#each statusFilters as [value, label] (value)}
                            <NativeSelect.Option {value}>
                                {label}
                            </NativeSelect.Option>
                        {/each}
                    </NativeSelect.Root>
                {:else}
                    <label class="sr-only" for={filterId}>
                        Filter by data origin
                    </label>
                    <NativeSelect.Root
                        id={filterId}
                        class="w-full sm:w-48"
                        bind:value={studio.consoleLists.environments.origin}
                    >
                        {#each originFilters as [value, label] (value)}
                            <NativeSelect.Option {value}>
                                {label}
                            </NativeSelect.Option>
                        {/each}
                    </NativeSelect.Root>
                {/if}
            </div>
        </div>
        <Tabs.Content value="environments">
            {#if !comparisons}{@render list()}{/if}
        </Tabs.Content>
        <Tabs.Content value="comparisons">
            {#if comparisons}{@render list()}{/if}
        </Tabs.Content>
    </Tabs.Root>

    <div
        role="status"
        class="flex flex-wrap items-center gap-2 text-sm text-muted-foreground"
    >
        <span>{summary.text}</span>
        {#if summary.active}
            <Button
                variant="link"
                size="sm"
                class="h-auto p-0"
                onclick={() => clearEnvironmentFilters(studio)}
            >
                Clear filters
            </Button>
        {/if}
    </div>

    <Collapsible.Root class="border-t pt-3">
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/help -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/help:rotate-90"
            />
            Import help and runner status
        </Collapsible.Trigger>
        <Collapsible.Content class="flex flex-col gap-3 pt-3">
            <div class="flex flex-wrap gap-2">
                <ActionButton
                    variant="ghost"
                    size="sm"
                    action={() => downloadEnvironmentTemplate(studio)}
                >
                    Get example JSONL
                </ActionButton>
                <Button
                    variant="ghost"
                    size="sm"
                    onclick={() => openEnvironmentCli(studio)}
                >
                    CLI commands
                </Button>
            </div>
            <p class="text-sm">
                Tools use recorded results. Unrecorded actions are coverage
                gaps; live systems are not called.
            </p>
            <WorkerCard worker={studio.environmentWorker} />
        </Collapsible.Content>
    </Collapsible.Root>
</div>
