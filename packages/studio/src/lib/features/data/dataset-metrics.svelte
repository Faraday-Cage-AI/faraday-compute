<script lang="ts">
    import { measurementCost } from "../environments/comparisons/measurements.ts";
    import { milliseconds, type MatchedMetrics } from "./dataset-history.ts";

    let {
        metrics,
        warmups,
        baselineLimit,
        candidateLimit,
    }: {
        metrics: MatchedMetrics;
        warmups: number;
        baselineLimit?: number | null;
        candidateLimit?: number | null;
    } = $props();

    const labels = {
        pass_rate: "Accuracy",
        p50_ms: "p50 latency",
        p95_ms: "p95 latency",
        tokens: "Tokens",
        recorded_usd: "Charges",
        usd_per_correct: "Cost / correct",
    } as const;
    type Key = keyof typeof labels;
    const keys = Object.keys(labels) as Key[];
    // At phone widths a wrapped digit can change the apparent price. Keep
    // all three values together in a column when a price needs more room.
    const longPrices = $derived(
        (["recorded_usd", "usd_per_correct"] as const).some((key) =>
            Object.values(metrics[key]).some(
                (value) => format(key, value, true).length > 9,
            ),
        ),
    );

    function format(key: Key, value: number | string | null, change = false) {
        if (value == null || value === "" || !Number.isFinite(Number(value)))
            return "—";
        const raw = Number(value);
        if (change && raw === 0) return "Same";
        const prefix = !change ? "" : raw < 0 ? "−" : "+";
        const n = Math.abs(raw);
        switch (key) {
            case "pass_rate":
                return (
                    prefix +
                    (n > 0 && n < 0.0001
                        ? "<0.01"
                        : (n * 100).toLocaleString(undefined, {
                              maximumFractionDigits: 2,
                          })) +
                    (change ? " pp" : "%")
                );
            case "tokens":
                return prefix + n.toLocaleString();
            case "p50_ms":
            case "p95_ms":
                return prefix + milliseconds(n);
            default:
                return prefix + measurementCost(n);
        }
    }
</script>

{#if baselineLimit || candidateLimit}
    <p class="text-xs text-muted-foreground">
        Latency includes waits for request limits.
        {#if baselineLimit === candidateLimit}
            Both runs allowed {baselineLimit} requests/min.
        {:else}
            Baseline {baselineLimit
                ? baselineLimit + " requests/min"
                : "unpaced"} · Candidate {candidateLimit
                ? candidateLimit + " requests/min"
                : "unpaced"}.
        {/if}
    </p>
{/if}
<div class="min-w-0 rounded-md border bg-background px-3 py-1">
    <table class="w-full table-fixed text-right text-xs tabular-nums">
        <caption class="sr-only">Candidate minus baseline</caption>
        <thead class="text-muted-foreground">
            <tr>
                <th scope="col" class="text-left">Metric</th>
                <th scope="col">Baseline</th>
                <th scope="col">Candidate</th>
                <th scope="col">Change</th>
            </tr>
        </thead>
        <tbody>
            {#each keys as key (key)}
                {@const metric = metrics[key]}
                {@const better =
                    metric.delta != null &&
                    (!key.endsWith("_ms") ||
                        baselineLimit === candidateLimit) &&
                    (key === "pass_rate"
                        ? Number(metric.delta) > 0
                        : Number(metric.delta) < 0)}
                <tr
                    class="border-t"
                    class:stack={longPrices &&
                        (key === "recorded_usd" || key === "usd_per_correct")}
                >
                    <th scope="row" class="text-left">{labels[key]}</th>
                    <td data-label="Baseline">
                        {format(key, metric.baseline)}
                    </td>
                    <td data-label="Candidate">
                        {format(key, metric.candidate)}
                    </td>
                    <td
                        data-label="Change"
                        class={better
                            ? "font-medium text-emerald-700 dark:text-emerald-400"
                            : metric.delta == null
                              ? "text-muted-foreground"
                              : "font-medium"}
                    >
                        {format(key, metric.delta, true)}
                    </td>
                </tr>
            {/each}
        </tbody>
    </table>
</div>
<p class="text-xs text-muted-foreground">
    Accuracy changes use percentage points. Charges cover model requests{warmups
        ? ", including warm-ups"
        : ""} only. A dash means unavailable.
</p>

<style>
    th,
    td {
        padding: 0.45rem 0.15rem;
        overflow-wrap: anywhere;
    }
    th {
        font-weight: 500;
    }
    th:first-child {
        width: 28%;
    }
    @container (max-width: 38rem) {
        thead,
        tbody,
        table {
            display: block;
        }
        tr {
            display: grid;
            grid-template-columns: repeat(3, minmax(0, 1fr));
        }
        thead th:first-child {
            display: none;
        }
        tbody th {
            grid-column: 1 / -1;
            width: auto;
            padding-bottom: 0;
        }
        th:first-child {
            width: auto;
        }
        td {
            padding-top: 0.15rem;
        }
        td:first-of-type,
        thead th:nth-child(2) {
            text-align: left;
        }
        td:nth-child(3),
        thead th:nth-child(3) {
            text-align: center;
        }
        tr.stack td {
            grid-column: 1 / -1;
            display: flex;
            justify-content: space-between;
            gap: 0.5rem;
            padding-block: 0.2rem;
        }
        tr.stack td::before {
            content: attr(data-label);
            color: var(--muted-foreground);
            font-weight: 400;
        }
        tr.stack td:last-child {
            padding-bottom: 0.45rem;
        }
    }
</style>
