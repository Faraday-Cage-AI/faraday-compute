<!-- A winding of the Faraday coil. The curves share a waist and open at the ends. -->
<svg
    aria-hidden="true"
    viewBox="0 0 398 184"
    fill="none"
    class="block w-full overflow-visible"
    stroke-width=".85"
>
    {#each Array.from({ length: 53 }, (_, i) => i) as i (i)}
        {@const t = i / 52}
        {@const u = Math.sin(t * Math.PI)}
        {@const x = 68 + t * 265}
        {@const y = 93 + 27 * Math.sin(2 * Math.PI * t - 0.25)}
        <ellipse
            cx={x}
            cy={y}
            rx={22 + 19 * u}
            ry={51 + 28 * Math.cos(2 * Math.PI * t) ** 2}
            transform={`rotate(${48 - t * 94} ${x} ${y})`}
            stroke="#264cce"
            stroke-opacity={0.24 + 0.53 * u}
            style:--offset={`${(i - 26) * 0.22}px`}
        />
    {/each}
</svg>

<style>
    @media (prefers-reduced-motion: no-preference) {
        ellipse {
            transition: translate 650ms cubic-bezier(0.16, 1, 0.3, 1);
        }
        svg:hover ellipse,
        :global(label:is(:hover, :focus-within)) svg ellipse {
            translate: 0 var(--offset);
        }
    }
</style>
