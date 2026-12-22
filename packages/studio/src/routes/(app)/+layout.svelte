<script lang="ts">
    import "../layout.css";
    import "./studio.css";
    import { onMount } from "svelte";
    import { afterNavigate, beforeNavigate } from "$app/navigation";
    import { rememberLinkedWorkspace } from "#lib/session/workspace-link.ts";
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
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import WorkspaceDirectory from "#lib/shell/workspace-directory.svelte";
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

    // Client-side navigation keeps this layout alive. A different workspace
    // must go through start() again, including when following browser history.
    beforeNavigate(({ to, willUnload, cancel }) => {
        if (willUnload || !to?.route.id) return;
        const ids = to.url.searchParams.getAll("workspace");
        if (
            !ids.length ||
            (ids.length === 1 &&
                ids[0] === studio.workspaceId &&
                !to.url.searchParams.has("invite"))
        )
            return;
        cancel();
        if (studio.workspaceSwitchIssue) {
            studio.notify(studio.workspaceSwitchIssue, true);
            return;
        }
        location.assign(to.url.href);
    });

    $effect(() => {
        if (
            studio.workspace &&
            studio.session &&
            !studio.invitation &&
            studio.canShowRecords(routePage())
        )
            rememberLinkedWorkspace(studio.workspaceId);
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
            class="mx-auto w-full max-w-[98rem] min-w-0 flex-1 px-4 py-5 outline-none md:px-7 md:py-6 xl:px-10 xl:py-7"
        >
            {#if studio.workspace && studio.canShowRecords(routePage())}
                {#if studio.workspace.workspace_role === "viewer"}<p
                        class="mb-3 rounded-lg border bg-muted p-3 text-sm"
                    >
                        View only. Ask a workspace admin to make changes.
                    </p>{/if}
                <WorkspaceBanners />
                {@render children()}
            {:else if studio.session?.role === "chooser"}
                <section
                    class="mx-auto mt-8 max-w-lg space-y-4 rounded-xl border p-5"
                >
                    <h2 class="text-xl font-semibold">Choose a workspace</h2>
                    <WorkspaceDirectory />
                </section>
            {:else}
                <WorkspaceGate />
            {/if}
        </main>
        <footer
            class="flex justify-between gap-4 px-4 py-4 text-xs text-muted-foreground md:px-6"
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
    {#if studio.workspace}
        <Dialog.Root bind:open={studio.workspaceMenu}>
            <Dialog.Content class="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
                <Dialog.Header>
                    <Dialog.Title>Workspaces</Dialog.Title>
                    <Dialog.Description>
                        Switch workspaces or manage who has access.
                    </Dialog.Description>
                </Dialog.Header>
                {#if studio.workspaceMenu}<WorkspaceDirectory />{/if}
            </Dialog.Content>
        </Dialog.Root>
    {/if}
    <ConnectDialog />
    <SignOutDialog bind:open={signOutOpen} />
    <SearchPalette bind:this={search} />
    <DetailHost />
    <!-- After DetailHost: a form opened from a detail view stacks above it. -->
    <FormHost />
</Sidebar.Provider>
