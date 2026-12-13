<script lang="ts">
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
            {#if results.length === 0}
                <Command.Empty forceMount class="text-muted-foreground">
                    No matching records.
                </Command.Empty>
            {/if}
        </Command.Root>
    </Dialog.Content>
</Dialog.Root>
