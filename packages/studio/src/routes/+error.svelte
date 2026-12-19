<script lang="ts">
    import { asset, resolve } from "$app/paths";
    import { page } from "$app/state";
    import { Button } from "#lib/components/ui/button/index.js";
    import { pageForRoute } from "#lib/navigation.ts";

    // Show a known screen name only. A failed URL or server message can contain private IDs.
    const missing = $derived(page.status === 404);
    const name = $derived(pageForRoute(page.route.id)?.label ?? "this page");
    const title = $derived(
        missing ? "Page not found" : `Couldn’t open ${name}`,
    );
</script>

<svelte:head>
    <title>{title} · Faraday Studio</title>
</svelte:head>

<main class="grid min-h-dvh place-items-center px-5 py-10 text-center">
    <div class="flex max-w-md flex-col items-center gap-6">
        <img
            src={asset("faraday-logo.svg")}
            width="36"
            height="36"
            alt="Faraday"
        />
        <h1 class="text-4xl font-semibold tracking-tight text-balance">
            {title}
        </h1>
        <div class="flex flex-wrap justify-center gap-2">
            {#if !missing}
                <!-- A failed dynamic import can stay rejected for the life of this document. -->
                <Button onclick={() => location.reload()}>Try again</Button>
            {/if}
            {#if page.route.id !== "/chat" && (missing || page.route.id !== "/(app)")}
                <Button
                    href={resolve("/(app)")}
                    data-sveltekit-reload
                    variant={missing ? "default" : "outline"}
                >
                    Back to overview
                </Button>
            {/if}
        </div>
    </div>
</main>
