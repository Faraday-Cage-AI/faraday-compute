<script lang="ts">
    import type { Metric } from "./releases.ts";

    const {
        measured,
        baseline,
        shadow,
    }: {
        measured?: Metric;
        baseline?: Metric;
        shadow: boolean;
    } = $props();
    const rows = $derived([
        { label: shadow ? "Shadow" : "Candidate", data: measured },
        { label: "Baseline", data: baseline },
    ]);
    const ms = (v: number | null | undefined) => (v == null ? "—" : v + " ms");
</script>

{#if measured || baseline}
    <div class="my-1 grid gap-2 rounded-md border p-2 text-xs tabular-nums">
        {#each rows as { label, data } (label)}
            {#if data}
                <div
                    role="group"
                    aria-label={label + " latency"}
                    class="grid gap-1"
                >
                    <div class="flex flex-wrap justify-between gap-x-2">
                        <strong>{label}</strong>
                        <span class="text-muted-foreground">
                            {data.total}
                            {data.total === 1 ? "request" : "requests"}
                        </span>
                    </div>
                    <div class="flex flex-wrap justify-between gap-x-2">
                        <span>Server p50 / p95</span>
                        <span>
                            {ms(data.service_p50_ms)} / {ms(
                                data.service_p95_ms,
                            )}
                        </span>
                    </div>
                    {#if data.service_timed != null && data.service_timed < data.total}
                        <p class="text-muted-foreground">
                            {data.service_timed} of {data.total} server timings available
                        </p>
                    {/if}
                    <div class="flex flex-wrap justify-between gap-x-2">
                        <span>Dispatch p95</span>
                        <span>{ms(data.p95_ms)}</span>
                    </div>
                </div>
            {/if}
        {/each}
        <p class="text-muted-foreground">
            Server time includes queue wait and dispatch for admitted requests.
        </p>
    </div>
{/if}
