<!-- A coil drawn from offset ellipses. Decorative only, never a run metric. -->
<svg
    class="pointer-events-none h-auto w-full text-primary"
    viewBox="0 0 264 164"
    aria-hidden="true"
    fill="none"
    stroke="currentColor"
    stroke-width=".75"
>
    {#each Array.from({ length: 39 }, (_, n) => n) as i (i)}
        {@const t = i / 38}
        {@const x = 61 + t * 142}
        {@const y = 82 + 16 * Math.cos(Math.PI * t)}
        <ellipse
            cx={x}
            cy={y}
            rx={28 + 23 * Math.sin(t * Math.PI)}
            ry={61 - 9 * Math.cos(t * 2 * Math.PI)}
            transform={`rotate(${29 - t * 66} ${x} ${y})`}
            stroke-opacity={0.2 + 0.63 * Math.sin(Math.PI * t)}
        />
    {/each}
</svg>
