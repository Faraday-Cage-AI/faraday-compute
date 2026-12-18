<!--
    @component
    Where a new comparison starts when the form cannot open yet: "Compare with frontier
    models" without any model endpoint, "Choose evaluation tasks" without an eligible
    environment, or a choice between several eligible environments. Environments whose
    sources no longer permit use are never offered. Opening it runs and charges nothing.
-->
<script lang="ts">
    import Search from "@lucide/svelte/icons/search";
    import ArrowRightIcon from "@lucide/svelte/icons/arrow-right";
    import { untrack } from "svelte";
    import { resolve } from "$app/paths";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        openEnvironmentImport,
        tryExampleEnvironment,
    } from "../list/actions.ts";
    import {
        compareEnvironment,
        eligibleEnvironments,
        type ComparisonChoice,
    } from "./actions.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const kind = untrack(
        () => (detail.params?.kind ?? "choose") as ComparisonChoice,
    );
    const model = untrack(() => detail.params?.model ?? "");
    const items = $derived(eligibleEnvironments(studio));
    let query = $state("");
    const matches = $derived(
        items.filter((item) =>
            [item.name, item.id, item.evidence_kind]
                .join(" ")
                .toLowerCase()
                .includes(query.trim().toLowerCase()),
        ),
    );
</script>

<div class="flex flex-col gap-4 text-sm">
    {#if kind === "endpoints"}
        <p>
            Add your model and an OpenAI, Anthropic or Gemini endpoint. Then
            choose a workflow and review the request budget.
        </p>
        <div class="flex flex-wrap gap-2">
            <Button href={resolve("/(app)/inference")}>Add a model</Button>
            <Button variant="outline" href={resolve("/(app)/models")}>
                View models
            </Button>
        </div>
    {:else if kind === "tasks"}
        <p>Import a workflow or start with the synthetic example.</p>
        <div class="flex flex-wrap gap-2">
            <ActionButton action={() => tryExampleEnvironment(studio)}>
                Use sample tasks
            </ActionButton>
            <Button
                variant="outline"
                onclick={() => openEnvironmentImport(studio)}
            >
                Import workflow
            </Button>
        </div>
    {:else}
        {#if items.length > 5}
            <label
                class="flex items-center gap-2 rounded-lg border px-3 focus-within:border-primary"
            >
                <Search class="size-4 text-muted-foreground" />
                <input
                    type="search"
                    aria-label="Search task sets"
                    placeholder="Search task sets"
                    class="h-11 min-w-0 flex-1 outline-none"
                    bind:value={query}
                />
            </label>
        {/if}
        <ul aria-label="Evaluation tasks" class="divide-y">
            {#each matches as environment (environment.id)}
                <li>
                    <Button
                        variant="ghost"
                        class="h-auto w-full justify-between gap-3 py-4 text-left whitespace-normal"
                        onclick={() =>
                            compareEnvironment(
                                studio,
                                environment.id,
                                model ? { models: [model] } : {},
                            )}
                    >
                        <span
                            class="flex min-w-0 flex-col gap-0.5 wrap-anywhere"
                        >
                            <strong class="font-medium">
                                {environment.name ||
                                    "Task set " + environment.id.slice(0, 8)}
                            </strong>
                            <small class="text-xs text-muted-foreground">
                                {environment.counts?.dev ?? 0} development · {environment
                                    .counts?.test ?? 0} held-out{environment.evidence_kind
                                    ? " · " + environment.evidence_kind
                                    : ""}
                            </small>
                        </span>
                        <ArrowRightIcon data-icon="inline-end" />
                    </Button>
                </li>
            {:else}
                <li class="py-5 text-center text-muted-foreground">
                    No matching task sets.
                    <button
                        class="text-primary hover:underline"
                        type="button"
                        onclick={() => (query = "")}
                    >
                        Clear search
                    </button>
                </li>
            {/each}
        </ul>
    {/if}
</div>
