<script lang="ts">
    import { resolve } from "$app/paths";
    import PageIcon from "#lib/shell/page-icon.svelte";
    import { pageForRoute } from "#lib/navigation.ts";
    import Chevron from "@lucide/svelte/icons/chevron-right";
    import type { OverviewStat } from "./overview.ts";

    let {
        stat,
        route,
        action,
        list,
    }: {
        stat: OverviewStat;
        route:
            | "/(app)/data"
            | "/(app)/training"
            | "/(app)/evals"
            | "/(app)/inference";
        action: string;
        list: boolean;
    } = $props();
    const destination = $derived(pageForRoute(route));
</script>

<a
    href={resolve(route)}
    aria-label={`${action} · ${stat.label} ${stat.value} · ${stat.note}`}
    class={[
        "relative items-center gap-x-2.5 px-2 py-3 outline-none hover:bg-muted focus-visible:bg-muted focus-visible:ring-2 focus-visible:ring-ring motion-safe:transition-colors",
        list
            ? "grid min-h-13 grid-cols-[auto_1fr] @min-[30rem]:flex"
            : "shortcut flex min-h-14 justify-center rounded-lg",
    ]}
>
    {#if destination}
        <PageIcon
            name={destination.id}
            class={[
                "shrink-0 text-primary",
                list ? "row-span-2 size-5" : "size-5.5",
            ]}
        />
    {/if}
    <span
        class="inline-flex items-baseline gap-2 font-medium tracking-[-.01em] whitespace-nowrap"
    >
        <span>{stat.label}</span>
        <span
            class="text-[.875rem] font-normal tracking-normal text-muted-foreground tabular-nums"
        >
            {stat.value}
        </span>
    </span>
    <span
        class={list
            ? "col-start-2 text-sm text-muted-foreground @min-[30rem]:ml-auto @min-[30rem]:text-right"
            : "sr-only"}
    >
        {stat.note}
    </span>
    {#if list}
        <Chevron
            class="hidden size-4 shrink-0 text-muted-foreground @min-[30rem]:block"
        />
    {/if}
</a>

<style>
    .shortcut::before {
        content: "";
        position: absolute;
        inset-inline-start: -0.25rem;
        height: 1.5rem;
        border-inline-start: 1px solid var(--border);
    }

    .shortcut:first-child::before {
        display: none;
    }

    @container (width < 44rem) {
        .shortcut:nth-child(odd)::before {
            display: none;
        }
    }

    @container (width < 24rem) {
        .shortcut {
            flex-direction: column;
            gap: 0.375rem;
        }
    }
</style>
