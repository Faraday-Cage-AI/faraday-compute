<script lang="ts">
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import ChevronDownIcon from "@lucide/svelte/icons/chevron-down";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import * as DropdownMenu from "#lib/components/ui/dropdown-menu/index.js";
    import * as Tabs from "#lib/components/ui/tabs/index.js";
    import Monitor from "#lib/features/inference/monitor.svelte";
    import Efficiency from "#lib/features/inference/efficiency.svelte";
    import OpenModels from "#lib/features/inference/catalog/open-models.svelte";
    import Catalog from "#lib/features/inference/catalog/catalog.svelte";
    import { selectInferenceView } from "#lib/features/inference/catalog/catalog.ts";
    import {
        openInferenceAliases,
        openInferenceApplications,
        openInferenceBudgets,
        openInferenceSetups,
    } from "#lib/features/inference/open.ts";
    import Playground from "#lib/features/inference/playground/playground.svelte";
    import { startInferenceSetup } from "#lib/features/inference/playground/playground.ts";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();

    const view = $derived(
        studio.inference.view === "playground"
            ? "playground"
            : studio.inference.view === "browse"
              ? "browse"
              : studio.inference.view === "benchmarks"
                ? "benchmarks"
                : studio.inference.view === "monitor"
                  ? "monitor"
                  : "models",
    );
</script>

{#snippet actions()}
    <McpLauncher
        goal={view === "benchmarks"
            ? "performance"
            : view === "monitor"
              ? "monitor"
              : "infer"}
    />
    <DropdownMenu.Root>
        <DropdownMenu.Trigger class={buttonVariants({ variant: "outline" })}>
            Manage
            <ChevronDownIcon data-icon="inline-end" />
        </DropdownMenu.Trigger>
        <DropdownMenu.Content align="end">
            <DropdownMenu.Item onSelect={() => openInferenceAliases(studio)}>
                Model names
            </DropdownMenu.Item>
            <DropdownMenu.Item onSelect={() => openInferenceBudgets(studio)}>
                Budgets
            </DropdownMenu.Item>
            <DropdownMenu.Item
                onSelect={() => openInferenceApplications(studio)}
            >
                Application access
            </DropdownMenu.Item>
            <DropdownMenu.Item onSelect={() => openInferenceSetups(studio)}>
                Saved setups
            </DropdownMenu.Item>
        </DropdownMenu.Content>
    </DropdownMenu.Root>
    <ActionButton
        class="rounded-full bg-foreground px-4 text-background hover:bg-foreground/85"
        action={() => startInferenceSetup(studio)}
    >
        <PlusIcon data-icon="inline-start" />
        Add endpoint
    </ActionButton>
{/snippet}

<div class="flex flex-col gap-4">
    <Tabs.Root
        bind:value={() => view, (value) => selectInferenceView(studio, value)}
        class="gap-3"
    >
        <div
            class="flex min-w-0 flex-wrap items-center justify-between gap-3 border-b pb-4"
        >
            <Tabs.List
                aria-label="Inference views"
                class="max-w-full overflow-x-auto"
            >
                <Tabs.Trigger value="models">Models</Tabs.Trigger>
                <Tabs.Trigger value="browse">Browse</Tabs.Trigger>
                <Tabs.Trigger value="playground">Playground</Tabs.Trigger>
                <Tabs.Trigger value="monitor">Monitor</Tabs.Trigger>
                <Tabs.Trigger value="benchmarks">Benchmarks</Tabs.Trigger>
            </Tabs.List>
            <div
                role="group"
                aria-label="Inference actions"
                class="flex flex-wrap items-center gap-2"
            >
                {@render actions()}
            </div>
        </div>
        <Tabs.Content value="models">
            {#if view === "models"}<Catalog />{/if}
        </Tabs.Content>
        <Tabs.Content value="browse">
            {#if view === "browse"}<OpenModels />{/if}
        </Tabs.Content>
        <Tabs.Content value="playground">
            {#if view === "playground"}<Playground />{/if}
        </Tabs.Content>
        <Tabs.Content value="monitor">
            {#if view === "monitor"}<Monitor />{/if}
        </Tabs.Content>
        <Tabs.Content value="benchmarks">
            {#if view === "benchmarks"}<Efficiency />{/if}
        </Tabs.Content>
    </Tabs.Root>
</div>
