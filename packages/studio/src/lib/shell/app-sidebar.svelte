<script lang="ts">
    import LogInIcon from "@lucide/svelte/icons/log-in";
    import LogOutIcon from "@lucide/svelte/icons/log-out";
    import PanelLeftCloseIcon from "@lucide/svelte/icons/panel-left-close";
    import PanelLeftOpenIcon from "@lucide/svelte/icons/panel-left-open";
    import { afterNavigate } from "$app/navigation";
    import { asset, resolve } from "$app/paths";
    import { page } from "$app/state";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Sidebar from "#lib/components/ui/sidebar/index.js";
    import * as Tooltip from "#lib/components/ui/tooltip/index.js";
    import { pageForRoute, pages, sections } from "#lib/navigation.ts";
    import { connectButton, connectionStatus } from "#lib/session/gate.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { PageId } from "#lib/state/types.ts";
    import { cn } from "#lib/utils.js";
    import { focusMain } from "./focus.ts";
    import { pageIcons } from "./page-icons.ts";

    let { onsignout }: { onsignout: () => void } = $props();

    const studio = useStudio();
    const sidebar = Sidebar.useSidebar();
    const current = $derived(pageForRoute(page.route.id));
    const button = $derived(connectButton(studio));
    const status = $derived(connectionStatus(studio));
    const collapsed = $derived(
        sidebar.state === "collapsed" && !sidebar.isMobile,
    );
    const collapseLabel = $derived(
        sidebar.open ? "Collapse sidebar" : "Expand sidebar",
    );
    const counts = $derived.by((): Partial<Record<PageId, number>> => {
        const workspace = studio.workspace;
        if (!workspace) return {};
        return {
            data: (workspace.artifacts ?? []).filter(
                (artifact) => artifact.kind === "snapshots",
            ).length,
            reviews: studio.corrections.filter(
                (correction) => correction.status === "pending",
            ).length,
        };
    });

    let navigatedFromSheet = false;

    afterNavigate(() => {
        if (!sidebar.openMobile) return;
        navigatedFromSheet = true;
        sidebar.setOpenMobile(false);
    });

    function sheetClosed(event: Event) {
        if (!navigatedFromSheet) return;
        navigatedFromSheet = false;
        // Focus stays on the new page rather than returning to the menu button.
        event.preventDefault();
        focusMain();
    }

    function connect() {
        if (studio.session) onsignout();
        else if (studio.token) studio.disconnect();
        else studio.requireConnection();
    }
</script>

{#snippet menu(section: (typeof sections)[number])}
    <nav aria-label={section.navigation}>
        <Sidebar.Menu class="gap-1">
            {#each pages.filter((item) => item.section === section.id) as item (item.id)}
                {@const Icon = pageIcons[item.id]}
                {@const count = counts[item.id]}
                <Sidebar.MenuItem data-page={item.id}>
                    <Sidebar.MenuButton
                        class="h-10 gap-3 rounded-lg px-2.5 text-[.98rem] data-active:bg-background data-active:shadow-[0_1px_3px_#14171c0a,0_0_0_1px_#14171c0a] [&_svg]:size-[1.08rem] [&_svg]:stroke-[1.65] data-active:[&_svg]:text-primary"
                        isActive={item.id === current?.id}
                        tooltipContent={item.label}
                    >
                        {#snippet child({ props })}
                            <a
                                {...props}
                                href={resolve(item.route)}
                                aria-label={item.label}
                                aria-current={item.id === current?.id
                                    ? "page"
                                    : undefined}
                            >
                                <Icon />
                                <span>{item.label}</span>
                            </a>
                        {/snippet}
                    </Sidebar.MenuButton>
                    {#if count !== undefined}
                        <Sidebar.MenuBadge
                            data-count={item.id}
                            class={[
                                "text-muted-foreground tabular-nums",
                                count === 0 && "hidden",
                            ]}
                        >
                            {count}
                        </Sidebar.MenuBadge>
                    {/if}
                </Sidebar.MenuItem>
            {/each}
        </Sidebar.Menu>
    </nav>
{/snippet}

<Sidebar.Root collapsible="icon" onMobileCloseAutoFocus={sheetClosed}>
    <Sidebar.Header
        class="flex-row items-center gap-1 py-3 group-data-[collapsible=icon]:flex-col"
    >
        <a
            href={resolve("/(app)")}
            aria-label="Faraday Compute"
            class="flex min-w-0 flex-1 items-center gap-2 rounded-md p-1 text-[16px] font-semibold tracking-tight text-foreground outline-hidden group-data-[collapsible=icon]:flex-none focus-visible:ring-2 focus-visible:ring-sidebar-ring"
        >
            <img
                src={asset("faraday-logo.svg")}
                width="26"
                height="26"
                alt=""
                class="size-6.5 shrink-0"
            />
            <span
                class="truncate leading-none group-data-[collapsible=icon]:hidden"
            >
                Faraday
                <span
                    class="text-[13px] font-normal tracking-normal text-muted-foreground"
                >
                    Compute
                </span>
            </span>
        </a>
        {#if !sidebar.isMobile}
            <Tooltip.Root>
                <Tooltip.Trigger>
                    {#snippet child({ props })}
                        <Button
                            {...props}
                            variant="ghost"
                            size="icon-sm"
                            aria-label={collapseLabel}
                            aria-expanded={sidebar.open}
                            onclick={() => sidebar.toggle()}
                        >
                            {#if sidebar.open}
                                <PanelLeftCloseIcon />
                            {:else}
                                <PanelLeftOpenIcon />
                            {/if}
                        </Button>
                    {/snippet}
                </Tooltip.Trigger>
                <Tooltip.Content side="right">{collapseLabel}</Tooltip.Content>
            </Tooltip.Root>
        {/if}
    </Sidebar.Header>

    <Sidebar.Content>
        {#each sections.filter((section) => section.id !== "resources") as section (section.id)}
            <Sidebar.Group class="py-2">
                {#if section.label}
                    <Sidebar.GroupLabel
                        class="text-[0.84rem] font-medium text-muted-foreground"
                    >
                        {section.label}
                    </Sidebar.GroupLabel>
                {/if}
                {@render menu(section)}
            </Sidebar.Group>
        {/each}
    </Sidebar.Content>

    <Sidebar.Footer class="gap-3 pb-3">
        {#each sections.filter((section) => section.id === "resources") as section (section.id)}
            {@render menu(section)}
        {/each}
        <Sidebar.Separator class="mx-0" />
        <div class="flex min-w-0 items-center gap-2 px-1">
            <span
                aria-hidden="true"
                class="flex size-6 shrink-0 items-center justify-center rounded-md bg-accent text-xs font-semibold text-accent-foreground"
            >
                {(
                    studio.workspace?.workspace_name ||
                    studio.workspace?.tenant ||
                    "F"
                )
                    .slice(0, 1)
                    .toUpperCase()}
            </span>
            <span
                class="flex min-w-0 flex-col leading-tight group-data-[collapsible=icon]:hidden"
            >
                <strong class="truncate text-sm font-semibold">
                    {studio.workspace?.workspace_name ||
                        studio.workspace?.tenant ||
                        "Workspace"}
                </strong>
                {#if studio.workspace?.workspace_role}
                    <small
                        class="truncate text-xs text-muted-foreground capitalize"
                    >
                        {studio.workspace.workspace_role}
                    </small>
                {:else if !studio.workspace}
                    <small class="truncate text-xs text-muted-foreground">
                        Not connected
                    </small>
                {/if}
            </span>
        </div>
        <div
            class="flex min-w-0 items-center justify-between gap-2 px-1 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:px-0"
        >
            <span
                data-connection={status.connected
                    ? "connected"
                    : "disconnected"}
                title={status.title || undefined}
                class="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground group-data-[collapsible=icon]:hidden"
            >
                <span
                    aria-hidden="true"
                    class={cn(
                        "size-1.5 shrink-0 rounded-full",
                        status.connected ? "bg-success" : "bg-border",
                    )}
                ></span>
                <span class="truncate">{status.text}</span>
            </span>
            <Tooltip.Root>
                <Tooltip.Trigger>
                    {#snippet child({ props })}
                        <Button
                            {...props}
                            variant="ghost"
                            size={collapsed ? "icon-sm" : "xs"}
                            disabled={button.disabled}
                            onclick={connect}
                        >
                            {#if collapsed}
                                {#if studio.session || studio.token}
                                    <LogOutIcon />
                                {:else}
                                    <LogInIcon />
                                {/if}
                            {/if}
                            <span class={cn(collapsed && "sr-only")}>
                                {button.label}
                            </span>
                        </Button>
                    {/snippet}
                </Tooltip.Trigger>
                <Tooltip.Content side="right" hidden={!collapsed}>
                    {button.label}
                </Tooltip.Content>
            </Tooltip.Root>
        </div>
    </Sidebar.Footer>
</Sidebar.Root>
