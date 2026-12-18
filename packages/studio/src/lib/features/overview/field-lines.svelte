<script lang="ts" module>
    // Project a closed winding onto the page. Draw the back turns first.
    const turns = Array.from({ length: 84 }, (_, i) => {
        const angle = (i / 84) * Math.PI * 2;
        const depth = Math.sin(angle);
        const twist = angle * 2 + Math.PI / 8;
        return {
            x: 200 + 130 * Math.cos(angle),
            y: 92 + 28 * depth - 22 * Math.sin(twist),
            rx: 18 + 14 * Math.cos(twist),
            ry: 49 + 12 * Math.sin(twist),
            rotation: 63 * Math.cos(angle + Math.PI / 8),
            depth,
        };
    }).sort((a, b) => a.depth - b.depth);
</script>

<svg
    aria-hidden="true"
    viewBox="0 0 400 185"
    fill="none"
    class="block w-full overflow-visible"
>
    {#each turns as turn (turn)}
        <ellipse
            cx={turn.x}
            cy={turn.y}
            rx={turn.rx}
            ry={turn.ry}
            transform={`rotate(${turn.rotation} ${turn.x} ${turn.y})`}
            stroke={`rgb(${75 - 60 * turn.depth} ${110 - 60 * turn.depth} 215)`}
            stroke-width={1.16 + turn.depth * 0.13}
            style:--offset={`${turn.depth * 9}px`}
        />
    {/each}
</svg>

<style>
    @media (prefers-reduced-motion: no-preference) {
        ellipse {
            transition: translate 540ms cubic-bezier(0.22, 0.7, 0.25, 1);
        }
        :global(label:is(:hover, :focus-within)) svg ellipse {
            translate: 0 var(--offset);
        }
    }
</style>
