<script lang="ts">
    import { resolve } from "$app/paths";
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
    <svg
        aria-hidden="true"
        viewBox="0 0 28 28"
        fill="none"
        stroke="currentColor"
        stroke-width="1.65"
        stroke-linecap="round"
        stroke-linejoin="round"
        class={["shrink-0 text-primary", list ? "row-span-2 size-5" : "size-6"]}
    >
        {#if route === "/(app)/data"}
            <ellipse
                cx="14"
                cy="6.5"
                rx="10"
                ry="4"
                fill="currentColor"
                fill-opacity=".14"
            />
            <path
                d="M4 6.5v14c0 2.2 4.5 4 10 4s10-1.8 10-4v-14M4 13.5c0 2.2 4.5 4 10 4s10-1.8 10-4"
            />
        {:else if route === "/(app)/training"}
            <path
                d="m3 19 10 5a2.3 2.3 0 0 0 2 0l10-5M3 14l10 5a2.3 2.3 0 0 0 2 0l10-5"
            />
            <path
                d="m3.5 8 9.5-4.75a2.3 2.3 0 0 1 2 0L24.5 8a1 1 0 0 1 0 1.8L15 14.55a2.3 2.3 0 0 1-2 0L3.5 9.8a1 1 0 0 1 0-1.8Z"
                fill="currentColor"
                fill-opacity=".14"
            />
        {:else if route === "/(app)/evals"}
            <circle
                cx="14"
                cy="14"
                r="10.75"
                fill="currentColor"
                fill-opacity=".08"
            />
            <path d="m9.25 14 3.25 3.25 6.5-6.5" stroke-width="2" />
        {:else}
            <path
                d="M10 18v.5a4 4 0 0 0 4 4h5l4 3v-3a3 3 0 0 0 2-3v-6a4 4 0 0 0-4-4h-1"
            />
            <path
                d="M7 3.5h9a4 4 0 0 1 4 4v6a4 4 0 0 1-4 4h-6l-5 3.75V17a4 4 0 0 1-2-3.5v-6a4 4 0 0 1 4-4Z"
                fill="currentColor"
                fill-opacity=".14"
            />
        {/if}
    </svg>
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
