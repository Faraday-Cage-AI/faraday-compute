<script lang="ts">
    import { resolve } from "$app/paths";
    import ChevronLeft from "@lucide/svelte/icons/chevron-left";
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
    class="flex min-h-16 shrink-0 items-center gap-2 bg-background px-4 md:px-7 lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,42%)_minmax(0,1fr)] xl:px-10"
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

        {#if studio.workspace && pageForRoute(page.route.id)?.id !== "overview"}
            <a
                href={resolve("/(app)")}
                aria-label="Back to overview"
                title="Back to overview"
                class="-ml-1.5 inline-flex min-h-9 items-center gap-1 rounded-lg px-1.5 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:ring-2"
            >
                <ChevronLeft class="size-4" />
                Overview
            </a>
        {:else}
            <h1 class="truncate text-[1.06rem] font-medium tracking-[-.015em]">
                {title}
            </h1>
        {/if}
    </div>
    <Button
        variant="ghost"
        class="h-10 min-w-10 rounded-xl text-muted-foreground sm:w-52 sm:justify-start sm:border-border sm:bg-card sm:px-3 sm:hover:border-input sm:hover:bg-card sm:hover:shadow-xs lg:w-full lg:max-w-[27rem] lg:justify-self-center"
        aria-keyshortcuts="Meta+K Control+K"
        onclick={onsearch}
    >
        <SearchIcon class="size-4" />
        <span class="font-normal max-sm:sr-only">Search workspace</span>
        <Kbd
            class="ml-auto rounded-md bg-muted px-1.5 font-sans text-xs text-muted-foreground max-sm:hidden"
        >
            ⌘ K
        </Kbd>
    </Button>
    <div class="flex shrink-0 items-center justify-end gap-1">
        {#if studio.session?.method === "cognito"}
            <Button
                variant="ghost"
                size="sm"
                onclick={() => studio.env.assign("/")}
            >
                Cloud
            </Button>
        {:else if studio.workspace?.workspace_name}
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
                <span class="max-w-32 truncate max-lg:sr-only">
                    {sidebar.state === "collapsed" && !sidebar.isMobile
                        ? studio.workspace.workspace_name
                        : "Workspaces"}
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
