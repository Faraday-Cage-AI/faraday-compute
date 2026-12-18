<script lang="ts">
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
        searchGroups,
        searchWorkspace,
        type SearchResult,
    } from "./search.ts";

    const studio = useStudio();
    const listId = $props.id();
    let open = $state(false);
    let query = $state("");
    let launcher: McpLauncher;
    const shortcuts = $derived(
        open
            ? matchingTasks(query).filter(
                  (task) =>
                      !studio.workspace?.private_mcp_directory ||
                      task in privateTasks,
              )
            : [],
    );
    function selectTask(goal: Goal) {
        const epoch = studio.epoch;
        pending = () => {
            if (epoch === studio.epoch && studio.connected) launcher.show(goal);
        };
        open = false;
    }
    // Runs once the palette has closed, so focus does not return to the trigger afterwards.
    let pending: (() => void) | null = null;

    const results = $derived(open ? searchWorkspace(studio, query) : []);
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
        query = "";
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

    function select(item: SearchResult) {
        pending = () => {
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
        if (isOpen || !pending) return;
        const run = pending;
        pending = null;
        run();
    }
</script>

<svelte:window onkeydown={keydown} />

<McpLauncher palette bind:this={launcher} />

<Dialog.Root bind:open onOpenChangeComplete={closed}>
    <Dialog.Content class="top-[15%] translate-y-0 gap-3 p-4 sm:max-w-lg">
        <Dialog.Header>
            <Dialog.Title>Search workspace</Dialog.Title>
            <Dialog.Description class="sr-only">
                Find pages and loaded records by name or ID.
            </Dialog.Description>
        </Dialog.Header>
        <Command.Root shouldFilter={false} class="p-0">
            <Command.Input
                bind:value={query}
                placeholder="Search names and IDs…"
                aria-label="Search names and IDs"
                aria-controls={listId}
                autocomplete="off"
            />
            <!-- The list has no viewport, so bits-ui leaves aria-controls to the caller. -->
            <Command.List id={listId} class="max-h-[min(24rem,60svh)]">
                {#if shortcuts.length}
                    <Command.Group heading="Faraday MCP">
                        {#each shortcuts as goal (goal)}
                            <Command.Item
                                value={"mcp:" + goal}
                                onSelect={() => selectTask(goal)}
                            >
                                <span class="min-w-0 flex-1 truncate">
                                    {tasks[goal][0]}
                                </span>
                                <span class="text-xs text-muted-foreground">
                                    MCP
                                </span>
                            </Command.Item>
                        {/each}
                    </Command.Group>
                {/if}
                {#each groups as group (group.action)}
                    <Command.Group heading={group.heading}>
                        {#each group.items as item (`${item.action}:${item.kind ?? ""}:${item.id}`)}
                            <Command.Item
                                value={`${item.action}:${item.kind ?? ""}:${item.id}`}
                                onSelect={() => select(item)}
                            >
                                <span class="min-w-0 flex-1 truncate">
                                    {item.name}
                                </span>
                                <span
                                    class="shrink-0 text-xs text-muted-foreground"
                                >
                                    {item.type}
                                </span>
                            </Command.Item>
                        {/each}
                    </Command.Group>
                {/each}
            </Command.List>
            <!-- Outside the listbox, which may only own groups and options. -->
            {#if results.length === 0 && !shortcuts.length}
                <Command.Empty forceMount class="text-muted-foreground">
                    No matching records.
                </Command.Empty>
            {/if}
        </Command.Root>
        {#if !query}
            <p class="border-t pt-2 text-xs text-muted-foreground">
                Type <kbd class="rounded bg-muted px-1 py-0.5 text-foreground">
                    MCP
                </kbd> for training, inference and evaluation tasks.
            </p>
        {/if}
    </Dialog.Content>
</Dialog.Root>
