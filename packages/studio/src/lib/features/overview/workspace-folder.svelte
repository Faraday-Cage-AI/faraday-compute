<script lang="ts">
    import { resolve } from "$app/paths";
    import Chevron from "@lucide/svelte/icons/chevron-right";
    import type { pages } from "#lib/navigation.ts";
    import type { Snippet } from "svelte";
    import type { OverviewStat } from "./overview.ts";
    let {
        stat,
        route,
        action,
        children,
        compact,
    }: {
        stat: OverviewStat;
        route: (typeof pages)[number]["route"];
        action: string;
        children: Snippet;
        compact: boolean;
    } = $props();
    const hideCount = $derived(!compact && stat.value === "0");
</script>

<a
    href={resolve(route)}
    aria-label={hideCount
        ? `${action} · ${stat.label} ${stat.note} · 0`
        : `${action} · ${stat.label} ${stat.value} ${stat.note}`}
    class={[
        "group relative flex min-w-0 items-center gap-3 transition-colors outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring",
        compact
            ? "px-2 py-3"
            : "flex-col rounded-xl pt-2 pb-4 @min-[44rem]:flex-row @min-[44rem]:gap-3 @min-[44rem]:px-3 @min-[44rem]:py-4",
    ]}
>
    <span class="folder" class:small={compact} aria-hidden="true">
        <svg viewBox="0 0 96 72" fill="none">
            <path
                d="M2 11C2 6.6 5.6 3 10 3H34Q37 3 39 5L44 10Q46 12 49 12H86Q94 12 94 20V61Q94 69 86 69H10Q2 69 2 61Z"
                fill="#8192bf"
                stroke="#798bb4"
            />
        </svg>
        <span class="sheet" class:filled={Number(stat.value) > 0}></span>
        <span class="cover">{@render children()}</span>
    </span>
    <span
        class={[
            "inline-flex items-center gap-2 text-[.98rem] font-medium",
            compact && "min-w-32",
        ]}
    >
        {stat.label}
        <span
            class={[
                "text-xs font-normal text-muted-foreground tabular-nums",
                hideCount && "sr-only",
            ]}
        >
            {stat.value}
        </span>
    </span>
    <span
        class={[
            "text-xs text-muted-foreground",
            compact ? "ml-auto text-right" : "sr-only",
        ]}
    >
        {stat.note}
    </span>
    {#if compact}<Chevron
            class="size-4 text-muted-foreground max-sm:hidden"
        />{/if}
</a>

<style>
    .folder {
        position: relative;
        flex-shrink: 0;
        width: 2.8rem;
        aspect-ratio: 4/3;
        filter: drop-shadow(0 1px 1px #344b7d0a);
        perspective: 250px;
    }
    .cover,
    .sheet {
        position: absolute;
        border-radius: 0.29rem;
        transition:
            transform 225ms cubic-bezier(0.2, 0.75, 0.2, 1),
            color 180ms;
    }
    .cover {
        inset: 26% 0 3%;
        display: grid;
        place-items: center;
        color: #3b5f96;
        border: 1px solid #a3b5e2;
        background: linear-gradient(
            170deg,
            #edf2ff 0%,
            #d7e4ff 35%,
            #b5c9f4 100%
        );
        box-shadow:
            inset 0 1px 0 white,
            inset 0 -1px 2px #6a91ca35,
            0 2px 3px #527eb922;
        transform-origin: bottom;
    }
    .sheet {
        inset: 20% 5% 10%;
        background: white;
        border: 1px solid #b2c6ea;
        border-radius: 4px;
    }
    .filled {
        inset-block-start: 14%;
        box-shadow: inset 0 4px var(--primary);
    }
    .cover :global(svg) {
        width: 1.17rem;
        height: 1.17rem;
    }
    .small {
        width: 2.15rem;
    }
    .small .cover,
    .small .sheet {
        border-radius: 3px;
    }
    .small .cover :global(svg) {
        width: 0.95rem;
        height: 0.95rem;
    }
    a:is(:hover, :focus-visible) .cover {
        color: var(--primary);
    }
    @media (prefers-reduced-motion: no-preference) {
        a:is(:hover, :focus-visible) .cover {
            transform: rotateX(-23deg);
        }
        a:is(:hover, :focus-visible) .sheet {
            transform: translateY(-15%) rotate(-3deg);
        }
        a:active .folder {
            transform: scale(0.97);
        }
    }
</style>
