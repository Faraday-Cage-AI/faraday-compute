<script lang="ts">
    import { workIndex } from "./work-search.ts";
    import { openTrainedModel } from "#lib/features/models/open.ts";
    import type { TrainedModel } from "#lib/features/models/types.ts";
    import { readSearchPage } from "#lib/features/models/inventory.ts";
    import { managedRunDetail } from "#lib/features/training/managed.ts";
    import { tick } from "svelte";
    import ArrowRight from "@lucide/svelte/icons/arrow-right";
    import CornerDownLeft from "@lucide/svelte/icons/corner-down-left";
    import Terminal from "@lucide/svelte/icons/terminal";
    import File from "@lucide/svelte/icons/file-text";
    import type { PageId } from "#lib/state/types.ts";
    import { pageForRoute } from "#lib/navigation.ts";
    import PageIcon from "./page-icon.svelte";
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import {
        matchingTasks,
        privateTasks,
        tasks,
        type Goal,
    } from "#lib/features/developer/mcp.ts";
    import { goto } from "$app/navigation";
    import { resolve } from "$app/paths";
    import * as Command from "#lib/components/ui/command/index.js";
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        initialSearchLimit,
        searchGroups,
        searchLimit,
        searchWorkspace,
        type SearchResult,
    } from "./search.ts";

    const studio = useStudio();
    const listId = $props.id();
    let open = $state(false);
    let query = $state("");
    let launcher: McpLauncher;
    let input: HTMLInputElement | null = $state(null);

    // The input stays mounted through the exit animation. Keep the results
    // in place until then, but stop accepting work as soon as closing begins.
    const visible = $derived(open || !!input);

    async function setQuery(value: string) {
        query = value;
        await tick();
        input?.focus();
    }

    function iconFor(item: SearchResult): PageId | undefined {
        const page = item.route && pageForRoute(item.route);
        if (page) return page.id;
        if (item.action === "model") return "models";
        if (item.action === "run") return "training";
        if (item.action === "artifact") return "data";
        if (item.action === "correction") return "reviews";
    }

    const shortcuts = $derived(
        visible
            ? matchingTasks(query).filter(
                  (task) =>
                      !studio.workspace?.private_mcp_directory ||
                      task in privateTasks,
              )
            : [],
    );
    function selectTask(goal: Goal) {
        if (!open) return;
        const epoch = studio.epoch;
        pending = () => {
            if (epoch === studio.epoch && studio.connected) launcher.show(goal);
        };
        open = false;
    }
    // Runs once the palette has closed, so focus does not return to the trigger afterwards.
    let pending: (() => void) | null = null;

    function newHistory() {
        const inventory = studio.modelInventory;
        const completeQuery =
            inventory.loaded &&
            !inventory.loading &&
            !inventory.errors.length &&
            !inventory.error &&
            !inventory.query &&
            !Object.keys(inventory.filters).length;
        return {
            epoch: studio.epoch,
            models: [] as TrainedModel[],
            next: completeQuery ? inventory.next_cursor : undefined,
            loading: false,
            failed: false,
            skipped: 0,
        };
    }
    let history = $state(newHistory());
    const active = $derived(
        visible && studio.connected && history.epoch === studio.epoch,
    );
    const work = $derived(
        active
            ? workIndex(studio.managed.items, [
                  ...history.models,
                  ...studio.modelInventory.items,
              ])
            : [],
    );
    // Reset the visible window as soon as the query changes.
    let expanded = $state({ query: "", limit: searchLimit });
    const limit = $derived(
        !query.trim()
            ? initialSearchLimit
            : expanded.query === query
              ? expanded.limit
              : searchLimit,
    );
    const matches = $derived(
        active ? searchWorkspace(studio, query, work, limit + 1) : [],
    );
    const results = $derived(matches.slice(0, limit));
    const more = $derived(query.trim().length > 0 && matches.length > limit);
    const canSearchOlder = $derived(
        active &&
            query.trim().length > 0 &&
            history.next !== null &&
            (studio.managed.items.length >= 100 ||
                !!studio.managed.error ||
                !!studio.modelInventory.next_cursor ||
                !!history.next),
    );
    const groups = $derived(
        searchGroups
            .map((group) => ({
                ...group,
                items: results.filter((item) => item.action === group.action),
            }))
            .filter((group) => group.items.length > 0),
    );

    /** Opens the palette once Studio is connected; otherwise starts connecting. */
    export function show() {
        if (!studio.requireConnection()) return;
        if (studio.accountOnly) void studio.connectCompanySession();
        pending = null;
        query = "";
        expanded = { query: "", limit: searchLimit };
        history = newHistory();
        open = true;
    }

    function modalOpen(): boolean {
        return (
            open ||
            studio.connectDialogOpen ||
            studio.detail !== null ||
            document.querySelector(
                '[role="dialog"][data-state="open"]:not([data-sidebar]), [role="alertdialog"][data-state="open"]',
            ) !== null
        );
    }

    function keydown(event: KeyboardEvent) {
        if (
            !(event.metaKey || event.ctrlKey) ||
            event.key?.toLowerCase() !== "k"
        )
            return;
        event.preventDefault();
        if (!modalOpen()) show();
    }

    async function loadOlder() {
        if (!open || !canSearchOlder || history.loading) return;
        const request = history;
        const current = () => open && active && request === history;
        const known = new Set(
            work
                .filter((item) => item.action === "model")
                .map((item) => item.id),
        );
        request.loading = true;
        request.failed = false;
        try {
            // The first page can overlap the 100 recent runs completely.
            // Skip that page once, then leave further reads to the user.
            for (let i = 0; i < 2; ++i) {
                const page = await readSearchPage(
                    studio,
                    request.next ?? undefined,
                );
                if (!current()) return;
                // A matching run may lack source names available in inventory.
                // workIndex merges both by ID.
                request.models.push(...page.items);
                request.next = page.next;
                request.skipped += page.skipped;
                if (
                    !page.next ||
                    page.items.some((model) => !known.has(model.id))
                )
                    break;
            }
        } catch {
            if (current()) request.failed = true;
        } finally {
            if (current()) {
                request.loading = false;
                input?.focus();
            }
        }
    }

    function select(item: SearchResult) {
        if (!open) return;
        const epoch = studio.epoch;
        pending = () => {
            if (epoch !== studio.epoch || !studio.connected) return;
            if (item.action === "model") {
                openTrainedModel(studio, {
                    id: item.id,
                    name: item.name,
                    base_model: item.base,
                });
                return;
            }
            if (item.action === "run") {
                const run = studio.managed.items.find(
                    (entry) => entry.id === item.id,
                );
                studio.openDetail(managedRunDetail(run ?? { id: item.id }));
                return;
            }
            if (item.action === "page") {
                if (item.route) void goto(resolve(item.route));
                return;
            }
            const key = `${item.action}:${item.kind ? `${item.kind}:` : ""}${item.id}`;
            const base = { key, title: item.name, label: item.type };
            if (item.action === "plan")
                studio.openDetail({
                    ...base,
                    view: "plan",
                    params: { id: item.id },
                });
            else if (item.action === "artifact")
                studio.openDetail({
                    ...base,
                    view: "artifact",
                    params: { kind: item.kind ?? "", id: item.id },
                });
            else if (item.action === "correction")
                studio.openDetail({
                    ...base,
                    view: "correction",
                    params: { id: item.id },
                });
            else
                studio.openDetail({
                    ...base,
                    view: "capability",
                    params: { id: item.id },
                });
        };
        open = false;
    }

    function closed(isOpen: boolean) {
        if (isOpen || open) return;
        history = newHistory();
        if (!pending) return;
        const run = pending;
        pending = null;
        run();
    }
</script>

<svelte:window onkeydown={keydown} />

<McpLauncher palette bind:this={launcher} />

{#snippet enterHint()}
    <Command.Shortcut
        aria-hidden="true"
        class="invisible group-data-selected/command-item:visible max-sm:hidden"
    >
        <CornerDownLeft class="size-4" />
    </Command.Shortcut>
{/snippet}

<Dialog.Root bind:open onOpenChangeComplete={closed}>
    <Dialog.Content
        class="top-[min(12dvh,7rem)] flex max-h-[85dvh] translate-y-0 flex-col gap-0 overflow-hidden rounded-2xl p-0 sm:max-w-xl"
    >
        <Dialog.Header class="sr-only">
            <Dialog.Title>Search workspace</Dialog.Title>
            <Dialog.Description>
                Find pages, trained models, runs and data by name or ID.
            </Dialog.Description>
        </Dialog.Header>
        <Command.Root shouldFilter={false} class="h-auto min-h-0 p-0">
            <div
                class="flex shrink-0 items-center border-b pr-14 pl-3 transition-colors focus-within:border-primary/40"
            >
                <Command.Input
                    bind:ref={input}
                    bind:value={query}
                    placeholder="Search names and IDs…"
                    aria-label="Search names and IDs"
                    aria-controls={listId}
                    autocomplete="off"
                />
                {#if query}
                    <button
                        type="button"
                        class="cursor-pointer rounded-md px-2 py-2 text-sm text-primary hover:bg-muted focus-visible:ring-2"
                        aria-label="Clear search"
                        onclick={() => setQuery("")}
                    >
                        Clear
                    </button>
                {/if}
            </div>
            <!-- The list has no viewport, so bits-ui leaves aria-controls to the caller. -->
            <Command.List
                id={listId}
                class="max-h-[min(33rem,62dvh)] min-h-0 p-1.5"
            >
                {#if shortcuts.length}
                    <Command.Group heading="Faraday MCP">
                        {#each shortcuts as goal (goal)}
                            <Command.Item
                                value={"mcp:" + goal}
                                onSelect={() => selectTask(goal)}
                            >
                                <Terminal
                                    aria-hidden="true"
                                    class="size-4.5 text-muted-foreground"
                                />
                                <span class="min-w-0 flex-1 truncate">
                                    {tasks[goal][0]}
                                </span>
                                {@render enterHint()}
                            </Command.Item>
                        {/each}
                    </Command.Group>
                {/if}
                {#each groups as group (group.action)}
                    <Command.Group heading={group.heading}>
                        {#each group.items as item (`${item.action}:${item.kind ?? ""}:${item.id}`)}
                            {@const icon = iconFor(item)}
                            <Command.Item
                                value={`${item.action}:${item.kind ?? ""}:${item.id}`}
                                onSelect={() => select(item)}
                            >
                                {#if icon}
                                    <PageIcon
                                        name={icon}
                                        class="size-4.5 text-muted-foreground"
                                    />
                                {:else}
                                    <File
                                        aria-hidden="true"
                                        class="size-4.5 text-muted-foreground"
                                    />
                                {/if}
                                <span class="min-w-0 flex-1">
                                    <span class="flex items-baseline gap-2">
                                        <span class="flex-1 truncate">
                                            {item.name}
                                        </span>
                                        {#if item.action !== "page" && item.type}
                                            <span
                                                class="max-w-[60%] truncate text-xs text-muted-foreground tabular-nums"
                                            >
                                                {item.type}
                                            </span>
                                        {/if}
                                    </span>
                                    {#if item.subtitle}
                                        <span
                                            class="block truncate text-xs text-muted-foreground"
                                        >
                                            {item.subtitle}
                                        </span>
                                    {/if}
                                </span>
                                {@render enterHint()}
                            </Command.Item>
                        {/each}
                    </Command.Group>
                {/each}
                {#if more}
                    <Command.Item
                        value="more-results"
                        onSelect={() => {
                            expanded = { query, limit: limit + searchLimit };
                            input?.focus();
                        }}
                    >
                        Show more results
                    </Command.Item>
                {:else if canSearchOlder}
                    <Command.Item
                        value="older-models"
                        onSelect={loadOlder}
                        disabled={history.loading}
                    >
                        <PageIcon
                            name="models"
                            class="size-4.5 text-muted-foreground"
                        />
                        <span class="min-w-0 flex-1 truncate">
                            {history.loading
                                ? "Looking for older models…"
                                : history.failed
                                  ? "Retry loading older models"
                                  : history.next
                                    ? "Load more models"
                                    : "Search older models"}
                        </span>
                        {@render enterHint()}
                    </Command.Item>
                {/if}
            </Command.List>
            {#if active && studio.accountOnly}
                <p
                    role="status"
                    class="px-4 py-2 text-xs text-muted-foreground"
                >
                    {studio.checkingSession
                        ? "Loading saved records…"
                        : "Couldn’t load saved records. Reopen search to retry."}
                </p>
            {:else if active && query.trim() && history.skipped}
                <p
                    role="status"
                    class="px-4 py-2 text-xs text-muted-foreground"
                >
                    Some saved models could not be checked.
                </p>
            {:else if results.length === 0 && !shortcuts.length && !canSearchOlder}
                <Command.Empty forceMount class="text-muted-foreground">
                    No matching records.
                </Command.Empty>
            {/if}
        </Command.Root>
        <div
            class="flex shrink-0 items-center justify-between gap-2 border-t bg-muted/50 px-3 py-1.5 text-xs text-muted-foreground"
        >
            <button
                class="inline-flex min-h-9 cursor-pointer items-center gap-2 rounded-lg px-2 font-medium text-foreground hover:bg-muted focus-visible:ring-2"
                type="button"
                onclick={() => setQuery(shortcuts.length ? "" : "MCP ")}
            >
                <Terminal class="size-4" aria-hidden="true" />
                {shortcuts.length ? "All results" : "MCP tasks"}
                <ArrowRight class="size-3.5" aria-hidden="true" />
            </button>
            <span class="mr-2 hidden gap-3 sm:flex" aria-hidden="true">
                <span>↑ ↓&nbsp; Navigate</span><span>↵&nbsp; Open</span>
            </span>
        </div>
    </Dialog.Content>
</Dialog.Root>
