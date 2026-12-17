<script lang="ts">
    import Chevrons from "@lucide/svelte/icons/chevrons-up-down";
    import Building from "@lucide/svelte/icons/building-2";
    import MenuIcon from "@lucide/svelte/icons/menu";
    import RefreshCwIcon from "@lucide/svelte/icons/refresh-cw";
    import SearchIcon from "@lucide/svelte/icons/search";
    import { page } from "$app/state";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Kbd } from "#lib/components/ui/kbd/index.js";
    import * as Sidebar from "#lib/components/ui/sidebar/index.js";
    import { pageForRoute } from "#lib/navigation.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";

    let { onsearch }: { onsearch: () => void } = $props();

    const studio = useStudio();
    const sidebar = Sidebar.useSidebar();
    const title = $derived(
        pageForRoute(page.route.id)?.label ?? "Faraday Compute",
    );
    let refreshing = $state(false);

    async function refresh() {
        refreshing = true;
        try {
            await studio.refreshWorkspace();
        } finally {
            refreshing = false;
        }
    }
</script>

<header
    class="flex min-h-15 shrink-0 items-center gap-2 border-b bg-background px-4 md:px-6 lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,40%)_minmax(0,1fr)]"
>
    <div class="flex min-w-0 flex-1 items-center gap-2">
        {#if sidebar.isMobile}
            <Button
                variant="ghost"
                size="icon-sm"
                class="-ml-1.5"
                aria-label="Toggle navigation"
                aria-expanded={sidebar.openMobile}
                onclick={() => sidebar.toggle()}
            >
                <MenuIcon />
            </Button>
        {/if}

        <h1
            class="truncate font-serif text-[1.6rem] leading-tight tracking-tight"
        >
            {title}
        </h1>
    </div>
    <Button
        variant="ghost"
        class="h-9 min-w-9 rounded-full text-muted-foreground sm:w-52 sm:justify-start sm:border-border sm:bg-muted/65 sm:px-3 lg:w-full"
        aria-keyshortcuts="Meta+K Control+K"
        onclick={onsearch}
    >
        <SearchIcon class="size-4" />
        <span class="font-normal max-sm:sr-only">Search workspace</span>
        <Kbd class="ml-auto bg-transparent font-sans text-xs max-sm:hidden">
            ⌘ K
        </Kbd>
    </Button>
    <div class="flex shrink-0 items-center justify-end gap-1">
        {#if studio.workspace?.workspace_name}
            <Button
                variant="ghost"
                size="sm"
                aria-label={"Workspaces · " +
                    (studio.workspace.workspace_name ??
                        studio.workspace.tenant)}
                aria-haspopup="dialog"
                onclick={() => (studio.workspaceMenu = true)}
            >
                <Building class="size-4" />
                <span class="max-w-44 truncate max-lg:sr-only">
                    Workspaces
                </span>
                <Chevrons
                    class="size-3.5 text-muted-foreground max-lg:hidden"
                />
            </Button>
        {/if}
        <Button
            variant="ghost"
            size="icon-sm"
            aria-label="Refresh workspace"
            disabled={!studio.workspace || refreshing}
            onclick={refresh}
        >
            <RefreshCwIcon class={cn(refreshing && "animate-spin")} />
        </Button>
    </div>
</header>
