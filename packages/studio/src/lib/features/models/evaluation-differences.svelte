<script lang="ts">
    import {
        differentSettings,
        settingLabels,
        type Observation,
        type EvaluationSettings,
    } from "./comparison.ts";

    let {
        baseline,
        candidate,
        labels = ["Baseline", "Candidate"],
    }: {
        baseline: Observation;
        candidate: Observation;
        labels?: string[];
    } = $props();

    function value(
        settings: EvaluationSettings,
        field: keyof EvaluationSettings,
    ) {
        if (field === "metric") return settings.metric.replaceAll("_", " ");
        if (field === "min_score")
            return settings.min_score.toLocaleString("en-US", {
                style: "percent",
                maximumFractionDigits: 12,
            });
        if (field === "request_timeout_seconds") return `${settings[field]} s`;
        return String(settings[field]);
    }
    const differences = $derived(differentSettings(baseline, candidate));
</script>

{#if baseline.settings && candidate.settings && differences.length}
    <table
        class="my-2 w-full table-fixed text-left text-sm [overflow-wrap:anywhere] tabular-nums"
    >
        <caption class="sr-only">Different evaluation settings</caption>
        <thead class="text-muted-foreground">
            <tr>
                <th class="w-2/5" scope="col">Setting</th>
                <th scope="col">{labels[0]}</th>
                <th scope="col">{labels[1]}</th>
            </tr>
        </thead>
        <tbody>
            {#each differences as field (field)}
                <tr class="border-t">
                    <th class="py-1 pr-1 font-medium" scope="row">
                        {settingLabels[field]}
                    </th>
                    <td>{value(baseline.settings, field)}</td>
                    <td>{value(candidate.settings, field)}</td>
                </tr>
            {/each}
        </tbody>
    </table>
    <p>Rechecks keep these settings. Use matching values on the next runs.</p>
{/if}
