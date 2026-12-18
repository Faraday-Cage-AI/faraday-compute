<script lang="ts">
    import { asset } from "$app/paths";
    import Plus from "@lucide/svelte/icons/plus";

    let { compact = false }: { compact?: boolean } = $props();
</script>

<span class="files" class:compact aria-hidden="true">
    <span class="page table-sheet">
        <svg viewBox="0 0 120 150" fill="none">
            <rect x="10" y="13" width="24" height="7" rx="1.5" fill="#369773" />
            <path d="M11 33H110V132H11Z" fill="#f0f8f5" />
            <path d="M11 33H110V45H11Z" fill="#99d5bc" />
            <path
                d="M11 33H110V132H11ZM35 34V132M65 34V132M11 45H110M11 57H110M11 69H110M11 81H110M11 93H110M11 105H110M11 117H110"
                stroke="#a1c7ba"
                stroke-width=".65"
            />
            <path
                d="M17 51h11m-11 12h7m-7 12h10m-10 12h12m-12 12h7m-7 12h11m-11 13h9M40 51h14m-14 12h20m-20 12h14m-14 12h16m-16 12h17m-17 12h10"
                stroke="#71b69a"
                stroke-width="2"
                stroke-linecap="round"
            />
        </svg>
    </span>
    <span class="page code-sheet">
        <svg viewBox="0 0 120 150" fill="none" stroke-linecap="round">
            <path
                d="M14 17h76M14 31h30M29 44h70M29 57h43M29 70h75M14 83h30M29 96h66M29 109h56M29 122h47M14 135h30"
                stroke="#c4c9d4"
                stroke-width="3"
            />
            <path
                d="M80 31h26M78 57h19M59 83h40M92 109h14M85 122h11"
                stroke="#f1a359"
                stroke-width="3"
            />
            <path
                d="M14 17h35M29 44h25M29 70h25M29 96h28M29 122h26"
                stroke="#d37b48"
                stroke-width="3"
            />
        </svg>
    </span>
    <span class="page cover">
        <img
            src={asset("faraday-coil.svg")}
            alt=""
            draggable="false"
            width="600"
            height="540"
        />
    </span>
    {#if !compact}
        <span class="add"><Plus class="size-5" strokeWidth={2.25} /></span>
    {/if}
</span>

<style>
    .files {
        display: block;
        position: relative;
        width: min(100%, 23rem);
        aspect-ratio: 1.6;
        margin-inline: auto;
        pointer-events: none;
    }
    .files.compact {
        width: 8.75rem;
        margin-bottom: 1.25rem;
    }
    .page {
        display: grid;
        place-items: center;
        position: absolute;
        top: 12%;
        left: 31%;
        width: 38%;
        aspect-ratio: 4/5;
        background: linear-gradient(135deg, #fff, #fcfcfa);
        border-radius: 7% / 5.6%;
        box-shadow:
            0 0 0 1px #1e24381a,
            0 2px 3px #383f520e,
            0 8px 14px -5px #28324d1a,
            0 12px 28px -6px #26304414;
        transform-origin: 50% 86%;
    }
    .table-sheet {
        transform: translate(-40%, 8%) rotate(-17deg);
    }
    .code-sheet {
        transform: translate(40%, 8%) rotate(17deg);
    }
    .cover {
        background: linear-gradient(145deg, #fff 32%, #f5f6f8);
        box-shadow:
            inset 0 0 0 1px white,
            0 0 0 1px #1e243816,
            0 1px 3px #33405e0c,
            0 6px 16px -2px #1e24381c,
            0 16px 36px -8px #252a371c;
        transform: translateY(-3%);
    }
    .cover img {
        width: 96%;
    }
    .add {
        position: absolute;
        right: 26%;
        bottom: 9%;
        width: 2.25rem;
        height: 2.25rem;
        display: grid;
        place-items: center;
        border-radius: 50%;
        color: white;
        background: var(--primary);
        box-shadow:
            0 1px 3px #14172824,
            0 4px 10px #28378a33,
            inset 0 0 0 1px #222a801a;
    }
    @container (width < 40rem) {
        .add {
            width: 1.32rem;
            height: 1.32rem;
            right: 19%;
            bottom: -1%;
        }
        .add :global(svg) {
            width: 0.85rem;
            height: 0.85rem;
        }
    }
    @media (prefers-reduced-motion: no-preference) {
        .page,
        .add {
            transition: transform 270ms cubic-bezier(0.22, 0.8, 0.2, 1);
        }
        :global(label:is(:hover, :focus-within)) .table-sheet {
            transform: translate(-53%, 5%) rotate(-23deg);
        }
        :global(label:is(:hover, :focus-within)) .code-sheet {
            transform: translate(53%, 5%) rotate(23deg);
        }
        :global(label:is(:hover, :focus-within)) .cover {
            transform: translateY(-10%);
        }
        :global(label:is(:hover, :focus-within)) .add {
            transform: translateY(-5%) scale(1.09);
        }
        :global(label:active) .add {
            transform: scale(0.95);
        }
    }
</style>
