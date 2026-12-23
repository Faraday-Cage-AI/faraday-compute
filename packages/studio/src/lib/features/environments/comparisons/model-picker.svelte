<!-- The submitted values stay in selection order, even while their rows are filtered out. -->
<script lang="ts">
    import Check from "@lucide/svelte/icons/check";
    import ChevronRight from "@lucide/svelte/icons/chevron-right";
    import Search from "@lucide/svelte/icons/search";
    import X from "@lucide/svelte/icons/x";
    import { resolve } from "$app/paths";
    import type { FormValues } from "#lib/forms/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import {
        modelChoices,
        type ModelChoice,
    } from "#lib/features/inference/model-labels.ts";

    import { reviewChoices } from "./reply-review.ts";
    import type { ComparisonEnvironment } from "./types.ts";

    let {
        blind = false,
        environment,
        values,
        select,
    }: {
        blind?: boolean;
        environment?: ComparisonEnvironment;
        values: FormValues;
        select: (models: string[]) => void;
    } = $props();

    const studio = useStudio();
    let query = $state("");
    let selectedOnly = $state(false);
    let input: HTMLInputElement;
    let list: HTMLDivElement;
    const models = $derived(
        blind ? reviewChoices(studio, environment) : modelChoices(studio),
    );
    const limit = $derived(blind ? 2 : 4);
    const needsSetup = $derived(
        blind && models.filter((m) => !m.reason).length < 2,
    );
    const selected = $derived(values.models as string[]);
    const terms = $derived(query.trim().toLowerCase().split(/\s+/));
    const matching = $derived(
        models.filter(
            (m) =>
                (!selectedOnly || selected.includes(m.name)) &&
                terms.every((t) => m.search.includes(t)),
        ),
    );
    const available = $derived(matching.filter((m) => !m.reason));
    const inactive = $derived(matching.filter((m) => m.reason));
    const blocked = $derived(
        selected.some(
            (name) => !models.some((m) => m.name === name && !m.reason),
        ),
    );
    const full = $derived(selected.length >= limit);

    function choose(name: string) {
        if (selected.includes(name)) {
            if (selected.length === 1) selectedOnly = false;
            select(selected.filter((value) => value !== name));
        } else if (!full) select([...selected, name]);
    }

    function clearSearch() {
        query = "";
        list.scrollTop = 0;
        input.focus();
    }
</script>

{#snippet row(choice: ModelChoice)}
    {@const checked = selected.includes(choice.name)}
    {@const disabled = !checked && (!!choice.reason || full)}
    <label
        class={cn(
            "relative flex min-h-14 items-center gap-3 rounded-lg px-3 py-2.5 transition-colors has-focus-visible:ring-2 has-focus-visible:ring-ring",
            checked ? "bg-accent" : !disabled && "hover:bg-muted",
            disabled
                ? "cursor-default text-muted-foreground"
                : "cursor-pointer",
        )}
        title={choice.name}
    >
        <input
            type="checkbox"
            class="absolute inset-0 size-full cursor-[inherit] opacity-0"
            {checked}
            {disabled}
            aria-label={[
                choice.title,
                choice.detail,
                choice.reason,
                selected[0] === choice.name && "Baseline",
            ]
                .filter(Boolean)
                .join(" · ")}
            onchange={() => choose(choice.name)}
        />
        <span class="flex min-w-0 flex-1 flex-col gap-0.5">
            <span class="font-medium wrap-anywhere">{choice.title}</span>
            {#if choice.detail}
                <span class="text-xs wrap-anywhere text-muted-foreground">
                    {choice.detail}
                </span>
            {/if}
        </span>
        {#if choice.reason}
            <span class="max-w-[40%] text-right text-xs text-muted-foreground">
                {choice.reason}
            </span>
        {:else if checked && selected[0] === choice.name}
            <span class="text-xs font-medium text-primary">Baseline</span>
        {/if}
        {#if !choice.reason || checked}
            <span
                aria-hidden="true"
                class={cn(
                    "flex size-5 shrink-0 items-center justify-center rounded-[5px] border transition-colors",
                    checked
                        ? "border-primary bg-primary text-white"
                        : "border-[#b8b9b6] bg-white",
                    disabled && "opacity-40",
                )}
            >
                {#if checked}<Check
                        class="studio-check size-3.5"
                        strokeWidth={3}
                    />{/if}
            </span>
        {/if}
    </label>
{/snippet}

<fieldset class="flex min-w-0 flex-col gap-3">
    <legend class="sr-only">Models</legend>
    {#if needsSetup}
        <p class="text-sm leading-relaxed text-muted-foreground" role="status">
            Use two funded endpoints that save replies for evaluation under this
            dataset’s approval.
            <a
                class="text-primary hover:underline"
                onclick={() => studio.closeForm()}
                href={resolve("/(app)/inference")}
            >
                Set up endpoints
            </a>
        </p>
    {/if}
    {#each selected as name (name)}
        <input type="hidden" name="models" value={name} />
    {/each}
    <div class="flex items-center justify-between gap-2">
        <span class="font-medium" aria-live="polite">
            {full
                ? limit + " of " + limit + " · Deselect to swap"
                : selected.length + " of " + limit + " selected"}
        </span>
        {#if !selected.length}
            <span class="text-xs text-muted-foreground">
                First pick is the baseline
            </span>
        {:else}
            <button
                type="button"
                class="text-xs font-medium text-primary hover:underline"
                aria-pressed={selectedOnly}
                onclick={() => {
                    selectedOnly = !selectedOnly;
                    query = "";
                    list.scrollTop = 0;
                }}
            >
                {selectedOnly ? "Show all models" : "Show selected"}
            </button>
        {/if}
    </div>
    <div
        class="flex h-11 items-center gap-2 rounded-lg border border-input bg-white px-3 focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/15"
    >
        <Search class="size-[1.125rem] shrink-0 text-muted-foreground" />
        <input
            bind:this={input}
            type="text"
            aria-label="Search models"
            placeholder="Search models, providers or IDs"
            autocomplete="off"
            class="h-full min-w-0 flex-1 bg-transparent outline-none placeholder:text-muted-foreground"
            oninput={() => (list.scrollTop = 0)}
            bind:value={query}
            onkeydown={(event) => {
                if (event.key === "Enter") event.preventDefault();
                if (event.key === "Escape" && query) {
                    event.preventDefault();
                    event.stopPropagation();
                    clearSearch();
                }
            }}
        />
        {#if query}
            <button
                type="button"
                aria-label="Clear search"
                class="-mr-1 p-1 text-muted-foreground hover:text-foreground"
                onclick={clearSearch}
            >
                <X class="size-4" />
            </button>
        {/if}
    </div>
    {#if blocked}
        <p role="alert" class="text-xs text-destructive">
            Remove unavailable models to continue.
            <button
                class="underline"
                type="button"
                onclick={() => {
                    selectedOnly = false;
                    select(
                        selected.filter((name) =>
                            models.some((m) => m.name === name && !m.reason),
                        ),
                    );
                }}
            >
                Remove unavailable
            </button>
        </p>
    {/if}
    <div
        bind:this={list}
        class="choices -mx-1 flex h-[min(29dvh,17rem)] min-h-0 flex-col gap-3 overflow-y-auto px-1 pt-0.5 pb-1 sm:h-[min(44dvh,28rem)]"
    >
        {#if !matching.length && (query || selectedOnly || !needsSetup)}
            <div class="flex flex-col items-center gap-2 py-6" role="status">
                <span>No matching models</span>
                <button
                    type="button"
                    class="text-primary hover:underline"
                    onclick={clearSearch}
                >
                    Reset filter
                </button>
            </div>
        {:else if !available.length && !query && !selectedOnly && !needsSetup}
            <p class="px-1 text-sm leading-relaxed text-muted-foreground">
                No models are available.
                <a
                    class="text-primary hover:underline"
                    onclick={() => studio.closeForm()}
                    href={resolve("/(app)/models")}
                >
                    Start inference
                </a>
                or
                <a
                    class="text-primary hover:underline"
                    onclick={() => studio.closeForm()}
                    href={resolve("/(app)/inference")}
                >
                    connect a provider
                </a>.
            </p>
        {/if}
        {#each ["Your models", "Provider models"] as group (group)}
            {@const entries = available.filter((m) => m.group === group)}
            {#if entries.length}
                <section aria-label={group} class="flex flex-col gap-0.5">
                    <h3
                        class="px-3 py-1 text-xs font-medium text-muted-foreground"
                    >
                        {group}
                    </h3>
                    {#each entries as choice (choice.name)}
                        {@render row(choice)}
                    {/each}
                </section>
            {/if}
        {/each}
        {#if inactive.length}
            <details
                class="group border-t pt-2"
                open={!!query || blocked || needsSetup}
            >
                <summary
                    class="flex cursor-pointer list-none items-center gap-1 px-2 py-2 text-xs font-medium text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden"
                >
                    <ChevronRight
                        class="size-4 transition-transform group-open:rotate-90"
                    />
                    Unavailable ({inactive.length})
                </summary>
                {#each inactive as choice (choice.name)}
                    {@render row(choice)}
                {/each}
            </details>
        {/if}
    </div>
</fieldset>

<style>
    /* The white layers move with the list, hiding the shadows at either end. */
    .choices {
        background:
            linear-gradient(white 35%, transparent) top / 100% 32px local,
            linear-gradient(transparent, white 65%) bottom / 100% 32px local,
            linear-gradient(#1a1f2312, transparent) top / 100% 12px scroll,
            linear-gradient(transparent, #1a1f2312) bottom / 100% 12px scroll;
        background-repeat: no-repeat;
    }
    .choices :global(.studio-check) {
        animation: checked 160ms var(--studio-ease);
    }
    @keyframes checked {
        from {
            opacity: 0;
            scale: var(--tab-scale, 0.8);
        }
    }
</style>
