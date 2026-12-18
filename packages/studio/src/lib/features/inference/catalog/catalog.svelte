<!--
    @component
    The Inference model catalog: model names and endpoints as cards with their status,
    operator-set prices, budget hold and allowance. Browsing and API examples never call a
    model; "Try model" opens the playground and checks an AWS connection only.
-->
<script lang="ts">
    import {
        modelLabels,
        modelChoices,
    } from "#lib/features/inference/model-labels.ts";
    import CodeIcon from "@lucide/svelte/icons/code";
    import RefreshCwIcon from "@lucide/svelte/icons/refresh-cw";
    import SparklesIcon from "@lucide/svelte/icons/sparkles";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import { resolve } from "$app/paths";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { startModelComparison } from "#lib/features/environments/open.ts";
    import { budgetMoney } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceAlias } from "../open.ts";
    import { refreshInference } from "../state.ts";
    import {
        clearCatalogSearch,
        inferenceCatalogEntries,
        inferenceCatalogState,
        matchingCatalogEntries,
        openCatalogModel,
        type CatalogEntry,
    } from "./catalog.ts";

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const id = $props.id();

    let search = $state<HTMLInputElement | null>(null);

    const query = $derived(studio.inference.catalogQuery);
    const total = $derived(inferenceCatalogEntries(studio).length);
    const matches = $derived(matchingCatalogEntries(studio, query));
    let includeInactive = $state(false);
    const paused = $derived(
        matches.filter(
            (e) => !e.alias && inferenceCatalogState(e) === "Paused",
        ),
    );
    const entries = $derived(
        !query.trim() && !includeInactive
            ? matches.filter(
                  (e) => e.alias || inferenceCatalogState(e) !== "Paused",
              )
            : matches,
    );
    const byName = $derived(
        new Map(modelChoices(studio).map((m) => [m.name, m])),
    );
    const pending = $derived(studio.inference.pending);

    const price = (value: unknown) =>
        value == null ? "Not set" : budgetMoney(value);
    const entryKey = (entry: CatalogEntry) =>
        `${entry.alias ? "name" : "endpoint"}:${entry.name}`;

    function clear() {
        clearCatalogSearch(studio);
        search?.focus();
    }
</script>

<div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-center gap-2">
        {#if total || query}<label class="sr-only" for="{id}-search">
                Search models
            </label>
            <Input
                id="{id}-search"
                type="search"
                placeholder="Search models"
                maxlength={120}
                class="min-w-0 max-sm:w-full sm:w-72"
                bind:ref={search}
                bind:value={studio.inference.catalogQuery}
            />
        {/if}
        {#if !query.trim() && paused.length}
            <Button
                variant="ghost"
                onclick={() => (includeInactive = !includeInactive)}
                aria-pressed={includeInactive}
            >
                {includeInactive
                    ? "Hide paused"
                    : "Show paused (" + paused.length + ")"}
            </Button>
        {/if}
        <ActionButton
            variant={total || query ? "outline" : "ghost"}
            class={!total && !query
                ? "ml-auto text-muted-foreground"
                : undefined}
            action={() => refreshInference(studio)}
        >
            <RefreshCwIcon data-icon="inline-start" />
            Refresh
        </ActionButton>
    </div>

    {#if studio.inferenceAliases?.errors?.length}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>
                Some model names could not be verified. Open Manage → Model
                names to review them.
            </Alert.Title>
        </Alert.Root>
    {/if}

    {#if paused.length && !entries.length && !query.trim()}
        <EmptyState
            artwork="inference"
            title="No active endpoints"
            description="Start inference from a saved model or connect a provider."
        >
            {#snippet action()}
                <Button href={resolve("/(app)/models")}>
                    View saved models
                </Button>
            {/snippet}
        </EmptyState>
    {:else if entries.length}
        <div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {#each entries as entry, index (entryKey(entry))}
                {@const e = entry.endpoint}
                {@const c = e?.config}
                {@const status = inferenceCatalogState(entry)}
                <article aria-labelledby="{id}-card-{index}" class="flex">
                    <Card.Root size="sm" class="w-full">
                        <Card.Header>
                            <div class="flex items-start justify-between gap-2">
                                <h2
                                    id="{id}-card-{index}"
                                    class="font-medium wrap-anywhere"
                                    title={entry.name}
                                >
                                    {modelLabel(entry.name)}
                                </h2>
                                <Badge
                                    variant={status === "Configured"
                                        ? "secondary"
                                        : "warning"}
                                >
                                    {status}
                                </Badge>
                            </div>
                            {#if c?.model !== entry.name || !c?.model}
                                <p
                                    class="text-sm wrap-anywhere text-muted-foreground"
                                >
                                    {modelLabel(
                                        c?.model ||
                                            entry.alias?.endpoint ||
                                            "Target unavailable",
                                    )}
                                </p>
                            {:else if byName.get(entry.name)?.subtitle}
                                <p
                                    class="text-sm wrap-anywhere text-muted-foreground"
                                >
                                    {byName.get(entry.name)?.subtitle}
                                </p>
                            {/if}
                        </Card.Header>
                        <Card.Content
                            class="flex flex-1 flex-col gap-3 text-sm"
                        >
                            <div class="flex flex-wrap gap-1.5">
                                <Badge variant="outline">
                                    {entry.alias
                                        ? `Model name · v${entry.alias.revision}`
                                        : c?.provider === "bedrock"
                                          ? "Amazon Bedrock"
                                          : c?.provider || "Endpoint"}
                                </Badge>
                                <Badge variant="outline">
                                    {!c
                                        ? "Capture settings unavailable"
                                        : c.trace?.consent
                                          ? "Content capture on"
                                          : "Metadata only"}
                                </Badge>
                            </div>
                            <dl class="grid grid-cols-3 gap-2">
                                <div class="flex flex-col">
                                    <dt class="text-xs text-muted-foreground">
                                        Input / 1M
                                    </dt>
                                    <dd>
                                        {price(
                                            c?.pricing?.input_usd_per_million,
                                        )}
                                    </dd>
                                </div>
                                <div class="flex flex-col">
                                    <dt class="text-xs text-muted-foreground">
                                        Output / 1M
                                    </dt>
                                    <dd>
                                        {price(
                                            c?.pricing?.output_usd_per_million,
                                        )}
                                    </dd>
                                </div>
                                <div class="flex flex-col">
                                    <dt class="text-xs text-muted-foreground">
                                        Hold / request
                                    </dt>
                                    <dd>
                                        {price(
                                            e?.budget?.config
                                                .reserve_per_request_usd,
                                        )}
                                    </dd>
                                </div>
                            </dl>
                            <div
                                class="flex flex-wrap items-center justify-between gap-2"
                            >
                                <span>
                                    {e
                                        ? `${e.requests_remaining ?? 0} ${e.requests_remaining === 1 ? "request" : "requests"} left`
                                        : "Target unavailable"}
                                </span>
                                {#if entry.alias}
                                    <Button
                                        variant="link"
                                        size="sm"
                                        class="h-auto px-0"
                                        onclick={() =>
                                            openInferenceAlias(
                                                studio,
                                                entry.name,
                                            )}
                                    >
                                        Manage name
                                    </Button>
                                {/if}
                            </div>
                            <div
                                class="mt-auto flex flex-wrap items-center gap-2"
                            >
                                <ActionButton
                                    disabled={pending}
                                    action={() =>
                                        openCatalogModel(
                                            studio,
                                            entry.name,
                                            "chat",
                                        )}
                                >
                                    <SparklesIcon data-icon="inline-start" />
                                    Try model
                                </ActionButton>
                                <ActionButton
                                    variant="outline"
                                    disabled={pending}
                                    action={() =>
                                        openCatalogModel(
                                            studio,
                                            entry.name,
                                            "code",
                                        )}
                                >
                                    <CodeIcon data-icon="inline-start" />
                                    Use API
                                </ActionButton>
                                {#if c}
                                    <ActionButton
                                        variant="link"
                                        class="px-0"
                                        disabled={pending}
                                        action={() =>
                                            startModelComparison(
                                                studio,
                                                c.name,
                                            )}
                                    >
                                        Benchmark
                                    </ActionButton>
                                {/if}
                            </div>
                        </Card.Content>
                    </Card.Root>
                </article>
            {/each}
        </div>
    {:else if query.trim()}
        <EmptyState
            title="No matching models"
            description="Try another name or base model."
        >
            {#snippet action()}
                <Button variant="outline" onclick={clear}>Clear search</Button>
            {/snippet}
        </EmptyState>
    {:else}
        <EmptyState
            title="Connect your first model"
            artwork="inference"
            description="Add an existing endpoint or train a model."
        >
            {#snippet action()}
                <div class="flex flex-wrap justify-center gap-2">
                    <Button variant="outline" href={resolve("/(app)/training")}>
                        View training
                    </Button>
                </div>
            {/snippet}
        </EmptyState>
    {/if}

    {#if total}
        <p class="text-xs text-muted-foreground">
            Operator-set token estimates. Holds are not charges. Availability is
            checked when you send.
        </p>
    {/if}
    {#if studio.endpoints.length === 200 || studio.inferenceAliases?.next_cursor}
        <p class="text-sm text-muted-foreground">
            Showing the first 200 endpoints and model names. Use Manage → Model
            names to find more names.
        </p>
    {/if}
</div>
