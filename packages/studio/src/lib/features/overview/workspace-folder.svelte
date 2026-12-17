<script lang="ts">
    import { resolve } from "$app/paths";
    import type { pages } from "#lib/navigation.ts";
    import type { Snippet } from "svelte";
    import type { OverviewStat } from "./overview.ts";
    let {
        stat,
        route,
        action,
        children,
    }: {
        stat: OverviewStat;
        route: (typeof pages)[number]["route"];
        action: string;
        children: Snippet;
    } = $props();
</script>

<a
    href={resolve(route)}
    aria-label={`${action} · ${stat.label} ${stat.value} ${stat.note}`}
    class="group relative flex min-w-0 flex-col items-center gap-3 rounded-xl py-4 transition-colors outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
>
    <span class="folder" aria-hidden="true">
        <svg viewBox="0 0 96 72" fill="none">
            <path
                d="M2 11C2 6.6 5.6 3 10 3H34Q37 3 39 5L44 10Q46 12 49 12H86Q94 12 94 20V61Q94 69 86 69H10Q2 69 2 61Z"
                fill="#dbd9d2"
                stroke="#cccac3"
            />
        </svg>
        <span class="sheet" class:filled={Number(stat.value) > 0}></span>
        <span class="cover">{@render children()}</span>
    </span>
    <span class="inline-flex items-center gap-1.5 text-sm font-medium">
        {stat.label}
        <span class="text-xs font-normal text-muted-foreground tabular-nums">
            {stat.value}
        </span>
    </span>
    <span
        class="absolute inset-x-0 top-full px-1 text-center text-xs text-muted-foreground opacity-0 transition-opacity sm:group-hover:opacity-100 sm:group-focus-visible:opacity-100"
    >
        {stat.note}
    </span>
</a>

<style>
    .folder {
        position: relative;
        width: clamp(5rem, 6.6vw, 6.8rem);
        aspect-ratio: 4/3;
        filter: drop-shadow(0 2px 1px #302a1a0b);
        perspective: 220px;
    }
    .cover,
    .sheet {
        position: absolute;
        border-radius: 0.55rem;
        transition: transform 180ms ease-out;
    }
    .cover {
        inset: 27% 0 3%;
        display: grid;
        place-items: center;
        color: #827f76;
        border: 1px solid #d0cec6;
        background: linear-gradient(#f2f1ed, #eae8e2);
        box-shadow: inset 0 1px 0 white;
        transform-origin: bottom;
    }
    .sheet {
        inset: 22% 6% 12%;
        background: #fff;
        border: 1px solid #d8d5cc;
        border-radius: 4px;
    }
    .filled {
        inset-block-start: 15%;
        box-shadow: inset 0 3px var(--primary);
    }
    a:is(:hover, :focus-visible) .cover {
        transform: rotateX(-20deg);
        color: var(--primary);
    }
    a:is(:hover, :focus-visible) .sheet {
        transform: translateY(-12%) rotate(-3deg);
    }
    @media (prefers-reduced-motion: reduce) {
        .folder * {
            transform: none !important;
            transition: none;
        }
    }
</style>
