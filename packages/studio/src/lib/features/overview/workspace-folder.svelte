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
        compact ? "px-2 py-3" : "flex-col rounded-xl pt-3 pb-5",
    ]}
>
    <span class="folder" class:small={compact} aria-hidden="true">
        <svg viewBox="0 0 96 72" fill="none">
            <path
                d="M2 11C2 6.6 5.6 3 10 3H34Q37 3 39 5L44 10Q46 12 49 12H86Q94 12 94 20V61Q94 69 86 69H10Q2 69 2 61Z"
                fill="#7395d2"
                stroke="#6686c2"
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
            compact
                ? "ml-auto text-right"
                : "absolute inset-x-0 top-full -mt-5 px-1 text-center opacity-0 transition-opacity sm:group-hover:opacity-100 sm:group-focus-visible:opacity-100",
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
        width: clamp(4.75rem, 6.55vw, 6.75rem);
        aspect-ratio: 4/3;
        filter: drop-shadow(0 3px 2px #344b7d10);
        perspective: 250px;
    }
    .cover,
    .sheet {
        position: absolute;
        border-radius: 0.52rem;
        transition:
            transform 225ms cubic-bezier(0.2, 0.75, 0.2, 1),
            color 180ms;
    }
    .cover {
        inset: 26% 0 3%;
        display: grid;
        place-items: center;
        color: #3b5f96;
        border: 1px solid #91afe1;
        background: linear-gradient(
            170deg,
            #deedff 0%,
            #c6defe 35%,
            #a4c6f4 100%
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
