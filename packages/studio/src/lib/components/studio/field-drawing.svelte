<script lang="ts">
    let {
        kind,
    }: {
        kind:
            | "model"
            | "training"
            | "files"
            | "environment"
            | "evaluation"
            | "inference";
    } = $props();
</script>

<!-- Small field drawings. The red contact is the centre of the Faraday mark. -->
<svg
    data-field={kind}
    width="108"
    height="82"
    viewBox="0 0 108 82"
    aria-hidden="true"
    focusable="false"
    class="mb-2 text-primary"
    fill="none"
    stroke="currentColor"
    stroke-width="1.25"
    stroke-linejoin="round"
    stroke-linecap="round"
>
    {#if kind === "model"}
        <g class="planes">
            <g transform="translate(54 41) scale(1 .55) rotate(45)">
                {#each [16, 12, 8, 4, 0, -4, -8, -12, -16] as step (step)}
                    <rect
                        x={step - 23}
                        y={step - 23}
                        width="46"
                        height="46"
                        rx="4"
                        fill="var(--background)"
                        stroke-width="1.6"
                    />
                {/each}
                <rect
                    class="contact"
                    x="-21"
                    y="-21"
                    width="10"
                    height="10"
                    rx="1"
                />
            </g>
        </g>
    {:else if kind === "files"}
        <g transform="translate(54 41) skewY(-18)">
            {#each [-22, 0, 22] as x (x)}
                <g transform="translate({x} 0)">
                    <rect
                        x="-17"
                        y="-22"
                        width="34"
                        height="44"
                        rx="2"
                        fill="var(--background)"
                    />
                    <path d="M-10-5H9 M-10 2H9 M-10 9H3" />
                    <rect
                        class:contact={x === 22}
                        x="-10"
                        y="-15"
                        width="5"
                        height="5"
                    />
                </g>
            {/each}
        </g>
    {:else if kind === "training"}
        <g class="planes">
            {#each [0, 1, 2, 3, 4, 5, 6, 7, 8] as n (n)}
                <path
                    d="M{10 + 3 * n} {44 + 3 * n} C{60 + n} {45 + 3 * n} {40 +
                        n} {12 + 3 * n} {74 + 3 * n} {12 + 3 * n}"
                />
            {/each}
        </g>
        <rect class="contact" x="83" y="21" width="6" height="6" rx=".5" />
    {:else if kind === "environment"}
        <g transform="translate(54 41)">
            {#each [0, 1, 2, 3, 4, 5, 6] as n (n)}
                <rect
                    x={-29 + 3 * n}
                    y={-29 + 3 * n}
                    width={58 - 6 * n}
                    height={58 - 6 * n}
                    rx="1"
                    transform="rotate({n * 7})"
                />
            {/each}
            <rect class="contact" x="-3" y="-3" width="6" height="6" rx=".5" />
        </g>
    {:else if kind === "evaluation"}
        <path class="datum" d="M10 67H98M54 11V67" />
        {#each [0, 1, 2, 3, 4, 5] as n (n)}
            <path
                d="M11 61C{33 + 5 * n} 61 {20 + 6 * n} {39 - 5 * n} {34 +
                    6 * n} {39 - 5 * n}S{64 + 2 * n} 61 97 61"
            />
        {/each}
        <rect class="contact" x="61" y="11" width="6" height="6" rx=".5" />
    {:else}
        <path class="datum" d="M8 41H100" />
        <g class="planes">
            {#each [-3, -2, -1, 0, 1, 2, 3] as n (n)}
                <path d="M8 41C26 41 26 {41 + 24 * n} 54 41S81 41 100 41" />
            {/each}
        </g>
        <rect class="contact" x="51" y="38" width="6" height="6" rx=".5" />
    {/if}
</svg>

<style>
    .datum {
        stroke: var(--muted-foreground);
        stroke-dasharray: 1 4;
        opacity: 0.5;
    }
    .contact {
        fill: #bc433b;
        stroke: none;
    }
    @media (prefers-reduced-motion: no-preference) {
        svg {
            animation: develop 340ms var(--studio-ease);
        }
        .planes {
            transform-origin: center;
            animation: expand 440ms var(--studio-ease);
        }
        .contact {
            animation: develop 230ms 110ms both;
        }
    }
    @keyframes expand {
        from {
            scale: 1 0.78;
        }
    }
    @keyframes develop {
        from {
            opacity: 0;
        }
    }
</style>
