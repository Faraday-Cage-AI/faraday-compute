<script lang="ts">
    const id = $props.id();
    let {
        kind,
    }: { kind: "model" | "inference" | "evaluation" | "environment" } =
        $props();
</script>

<!-- The eight contacts and the red core on the top plate follow the Faraday mark. -->
<svg class="mb-3 w-32" viewBox="0 0 144 112" aria-hidden="true" fill="none">
    <defs>
        <linearGradient id="{id}-face" x1="0" x2="1" y1="0" y2="1">
            <stop stop-color="#f5f9ff" />
            <stop offset=".48" stop-color="#d4e2ff" />
            <stop offset="1" stop-color="#91b1fd" />
        </linearGradient>
        <linearGradient id="{id}-edge">
            <stop stop-color="#385ab5" />
            <stop offset=".46" stop-color="#83a9f4" />
            <stop offset=".5" stop-color="#cedfff" />
            <stop offset=".57" stop-color="#668edf" />
            <stop offset="1" stop-color="#254ba8" />
        </linearGradient>
        <radialGradient id="{id}-shade">
            <stop stop-color="#17376c" stop-opacity=".23" />
            <stop offset="1" stop-color="#244797" stop-opacity="0" />
        </radialGradient>
    </defs>
    <ellipse cx="72" cy="90" rx="70" ry="20" fill="url(#{id}-shade)" />
    {#each [2, 1, 0] as layer (layer)}
        <g transform="translate(0 {layer * 15 + 7})">
            <g class="plate" style:--lift={`${-3 * (2 - layer)}px`}>
                <path
                    d="M16 31V36Q16 39 21 42L64 65Q72 69 80 65L123 42Q128 39 128 36V31"
                    fill="url(#{id}-edge)"
                    stroke="#345dad"
                    stroke-width=".6"
                />
                <path
                    d="M21 26L64 3Q72 -1 80 3L123 26Q133 31 123 36L80 59Q72 63 64 59L21 36Q11 31 21 26Z"
                    fill="url(#{id}-face)"
                    stroke="#84a8f6"
                    stroke-width=".8"
                />
                <path
                    d="M17 33L64 58Q72 62 80 58L127 33"
                    stroke="white"
                    stroke-opacity=".95"
                />
                {#if layer}
                    <path
                        d="M21 26L64 3Q72 -1 80 3L123 26Q133 31 123 36L80 59Q72 63 64 59L21 36Q11 31 21 26Z"
                        fill="#23489e"
                        fill-opacity={layer === 2 ? 0.68 : 0.35}
                    />
                {:else if kind === "inference"}
                    <path
                        d="M42 31H49L53 26L58 37L65 17L73 45L79 23L85 37L90 29L93 31H102"
                        stroke="#274bc2"
                        stroke-width="3"
                        stroke-linejoin="round"
                        stroke-linecap="round"
                    />
                {:else}
                    <g transform="matrix(.88 .47 -.88 .47 72 31)">
                        <rect
                            x="-24"
                            y="-24"
                            width="48"
                            height="48"
                            rx="8"
                            fill="#fff"
                            opacity=".65"
                            stroke="#7299ed"
                        />
                        {#if kind === "evaluation"}
                            <path
                                d="M-12 13V4M0 13V-12M12 13V-4"
                                stroke="#2950be"
                                stroke-width="7"
                                stroke-linecap="round"
                            />
                        {:else if kind === "environment"}
                            <path
                                d="M-7 -13L-16 0L-7 13M7 -13L16 0L7 13"
                                stroke="#2d54b8"
                                stroke-width="5"
                                stroke-linecap="round"
                                stroke-linejoin="round"
                            />
                        {:else}
                            {#each [0, 1, 2, 3, 4, 5, 6, 7, 8] as i (i)}
                                <rect
                                    x={(i % 3) * 13 - 18}
                                    y={Math.floor(i / 3) * 13 - 18}
                                    width="10"
                                    height="10"
                                    rx="2"
                                    fill={i === 4 ? "#c43f35" : "#21468d"}
                                />
                            {/each}
                        {/if}
                    </g>
                {/if}
            </g>
        </g>
    {/each}
</svg>

<style>
    @media (prefers-reduced-motion: no-preference) {
        .plate {
            transition: translate 0.38s cubic-bezier(0.2, 0.7, 0.19, 1);
        }
        svg:hover .plate {
            translate: 0 var(--lift);
        }
    }
</style>
