<!--
    @component
    A line chart of one training metric by optimizer step, drawn with SVG attributes
    only. Each point has a "Step N: value" title.
-->
<script lang="ts">
    import type { MetricChart } from "./metrics.ts";

    interface Props {
        chart: MetricChart;
    }

    let { chart }: Props = $props();
</script>

<svg
    class="h-auto w-full text-xs"
    viewBox="0 0 {chart.width} 196"
    role="img"
    aria-label={chart.label}
>
    {#each chart.ticks as tick, index (index)}
        <line
            class="stroke-border"
            x1="58"
            x2={chart.right}
            y1={tick.y}
            y2={tick.y}
        />
        <text
            class="fill-muted-foreground"
            x="50"
            y={tick.y + 4}
            text-anchor="end"
        >
            {tick.label}
        </text>
    {/each}
    <polyline
        class="fill-none stroke-primary"
        stroke-width="2"
        points={chart.line}
    />
    {#each chart.dots as dot, index (index)}
        <circle class="fill-primary" cx={dot.x} cy={dot.y} r="3">
            <title>{dot.title}</title>
        </circle>
    {/each}
    <text class="fill-muted-foreground" x="58" y="177">0</text>
    <text
        class="fill-muted-foreground"
        x={chart.right}
        y="177"
        text-anchor="end"
    >
        {chart.maxStep}
    </text>
    <text
        class="fill-muted-foreground"
        x={chart.width / 2}
        y="194"
        text-anchor="middle"
    >
        Optimizer step
    </text>
</svg>
