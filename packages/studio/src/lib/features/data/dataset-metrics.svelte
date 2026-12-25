<script lang="ts">
    import { measurementCost } from "../environments/comparisons/measurements.ts";
    import { milliseconds, type MatchedMetrics } from "./dataset-history.ts";

    let {
        metrics,
        warmups,
    }: {
        metrics: MatchedMetrics;
        warmups: number;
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
                return (
                    prefix + (n > 0 && n < 0.1 ? "<0.1 ms" : milliseconds(n))
                );
            default:
                return prefix + measurementCost(n);
        }
    }
</script>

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
                    (key === "pass_rate"
                        ? Number(metric.delta) > 0
                        : Number(metric.delta) < 0)}
                <tr class="border-t">
                    <th scope="row" class="text-left">{labels[key]}</th>
                    <td>{format(key, metric.baseline)}</td>
                    <td>{format(key, metric.candidate)}</td>
                    <td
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
    @container (max-width: 29rem) {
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
    }
</style>
