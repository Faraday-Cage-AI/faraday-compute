<script lang="ts">
    import "../layout.css";
    import { onMount } from "svelte";
    import { afterNavigate } from "$app/navigation";
    import { page } from "$app/state";
    import FormHost from "#lib/components/studio/form-host.svelte";
    import * as Sidebar from "#lib/components/ui/sidebar/index.js";
    import { pageForRoute } from "#lib/navigation.ts";
    import { updatedLabel } from "#lib/session/gate.ts";
    import AppSidebar from "#lib/shell/app-sidebar.svelte";
    import ConnectDialog from "#lib/shell/connect-dialog.svelte";
    import DetailHost from "#lib/shell/detail-host.svelte";
    import NoticeRegion from "#lib/shell/notice-region.svelte";
    import SearchPalette from "#lib/shell/search-palette.svelte";
    import SignOutDialog from "#lib/shell/sign-out-dialog.svelte";
    import TopBar from "#lib/shell/top-bar.svelte";
    import WorkspaceBanners from "#lib/shell/workspace-banners.svelte";
    import WorkspaceGate from "#lib/shell/workspace-gate.svelte";
    import { useStudio } from "#lib/state/context.ts";

    let { children } = $props();

    const studio = useStudio();
    let main = $state<HTMLElement>();
    let search = $state<{ show(): void }>();
    let signOutOpen = $state(false);

    const routePage = () => pageForRoute(page.route.id)?.id ?? "overview";

    onMount(() => {
        studio.pageChanged(routePage());
        void studio.start();
    });

    afterNavigate(({ from }) => {
        if (!from) return;
        // Stops page polls, closes the detail view and resets the filter and selection.
        studio.pageChanged(routePage());
        // Move keyboard and screen reader focus to the new page, as the original Studio did.
        main?.focus({ preventScroll: true });
        window.scrollTo({ top: 0, left: 0, behavior: "instant" });
    });
</script>

<a
    href="#main"
    class="sr-only rounded-md bg-primary px-3 py-2 text-primary-foreground focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50"
>
    Skip to content
</a>
<Sidebar.Provider>
    <AppSidebar onsignout={() => (signOutOpen = true)} />
    <Sidebar.Inset class="min-w-0">
        <TopBar onsearch={() => search?.show()} />
        <main
            id="main"
            tabindex="-1"
            bind:this={main}
            class="w-full flex-1 p-4 outline-none md:p-6"
        >
            {#if studio.workspace}
                <WorkspaceBanners />
                {@render children()}
            {:else}
                <WorkspaceGate />
            {/if}
        </main>
        <footer
            class="flex justify-between gap-4 border-t px-4 py-3.5 text-xs text-muted-foreground md:px-6"
        >
            <span>{updatedLabel(studio.updated)}</span>
            <a
                href="/docs"
                target="_blank"
                rel="external noreferrer"
                class="hover:text-foreground"
            >
                API reference <span aria-hidden="true">↗</span>
            </a>
        </footer>
    </Sidebar.Inset>
    <NoticeRegion />
    <ConnectDialog />
    <SignOutDialog bind:open={signOutOpen} />
    <SearchPalette bind:this={search} />
    <DetailHost />
    <!-- After DetailHost: a form opened from a detail view stacks above it. -->
    <FormHost />
</Sidebar.Provider>
