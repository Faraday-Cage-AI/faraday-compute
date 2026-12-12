<script lang="ts">
    import "./layout.css";
    import { afterNavigate } from "$app/navigation";
    import { asset, resolve } from "$app/paths";
    import { page } from "$app/state";
    import { pageForRoute, pages, sections } from "#lib/navigation.ts";

    let { children } = $props();
    let main = $state<HTMLElement>();
    const current = $derived(pageForRoute(page.route.id));

    afterNavigate(({ from }) => {
        // Move keyboard and screen reader focus to the new page, as the original Studio did.
        if (from) main?.focus({ preventScroll: true });
    });
</script>

<a
    href="#main"
    class="sr-only rounded-md bg-primary px-3 py-2 text-primary-foreground focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50"
>
    Skip to content
</a>
<div class="flex min-h-svh">
    <aside
        class="flex w-52 shrink-0 flex-col border-r bg-sidebar px-2.5 pt-4.5 pb-3.5"
    >
        <a
            href={resolve("/")}
            aria-label="Faraday Compute"
            class="mb-7 flex items-center gap-2 px-1.5 text-[17px] font-semibold tracking-tight"
        >
            <img
                src={asset("faraday-logo.svg")}
                width="26"
                height="26"
                alt=""
            />
            <span class="leading-none">
                FARADAY
                <span
                    class="block text-[10px] font-medium tracking-normal text-muted-foreground"
                >
                    Compute
                </span>
            </span>
        </a>
        {#each sections as section (section.id)}
            {#if section.label}
                <div
                    class="px-2.5 pt-5 pb-1.5 text-[11px] font-medium text-muted-foreground"
                >
                    {section.label}
                </div>
            {/if}
            <nav
                aria-label={section.navigation}
                class={[
                    "flex flex-col gap-0.5",
                    section.id === "resources" && "mt-auto pt-4",
                ]}
            >
                {#each pages.filter((item) => item.section === section.id) as item (item.id)}
                    <a
                        href={resolve(item.path)}
                        aria-current={item.id === current?.id
                            ? "page"
                            : undefined}
                        class="flex min-h-9 items-center rounded-md px-2.5 text-sidebar-foreground hover:bg-muted aria-[current=page]:bg-sidebar-accent aria-[current=page]:text-sidebar-accent-foreground"
                    >
                        {item.label}
                    </a>
                {/each}
            </nav>
        {/each}
    </aside>
    <div class="flex min-w-0 flex-1 flex-col">
        <header class="flex h-14 shrink-0 items-center border-b px-6">
            <h1 class="truncate text-lg font-semibold tracking-tight">
                {current?.label ?? "Faraday Compute"}
            </h1>
        </header>
        <main
            id="main"
            tabindex="-1"
            bind:this={main}
            class="w-full flex-1 p-6 outline-none"
        >
            {@render children()}
        </main>
        <footer
            class="flex justify-between border-t px-6 py-3.5 text-xs text-muted-foreground"
        >
            <span>No data loaded</span>
            <a
                href="/docs"
                target="_blank"
                rel="external noreferrer"
                class="hover:text-foreground"
            >
                API reference <span aria-hidden="true">↗</span>
            </a>
        </footer>
    </div>
</div>
