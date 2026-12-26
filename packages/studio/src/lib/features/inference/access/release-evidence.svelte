<script lang="ts">
    import { timestamp } from "#lib/format/index.ts";
    import { percent, type Stage } from "./releases.ts";
    const { stage }: { stage: Stage } = $props();
    const limits = $derived(stage.policy);
</script>

<p class="text-xs text-muted-foreground">
    Per stage · {limits.min_samples} reviewed · ≥ {percent(limits.min_score)} correct
    · ≤ {percent(limits.max_error_rate)} errors · Dispatch p95 ≤ {limits.max_p95_ms}
    ms
    {#if limits.max_service_p95_ms != null}
        · Server p95 including queue time ≤ {limits.max_service_p95_ms} ms
    {/if}
</p>
<details class="rounded-md border p-2 text-xs">
    <summary class="cursor-pointer">Models and evaluation evidence</summary>
    {#each [stage.baseline, stage.candidate] as item, i (item.endpoint)}
        <div class="mt-2 flex flex-col gap-1 border-t pt-2 break-all">
            <strong>
                {i === 0 ? "Baseline" : "Candidate"} · {item.endpoint}
            </strong>
            <p>
                {percent(item.score)} · {item.metric} · {item.total} held-out tasks
            </p>
            <p>
                {#if item.lease_expires_at != null}Lease ends {timestamp(
                        item.lease_expires_at * 1000,
                    )} ·
                {/if} ${item.reserve_usd}
                held per request
            </p>
            {#each [["Artifact", item.artifact_sha256], ["Weights", item.weights_sha256], ["Dataset", item.dataset_sha256], ["Benchmark", item.benchmark_sha256], ["Policy", item.policy_sha256], ["Deployment", item.deployment_sha256], ["Endpoint", item.endpoint_digest], ["Budget", item.budget_digest]] as pair (pair[0])}
                {#if pair[1]}<span>
                        {pair[0]} · <code>{pair[1]}</code>
                    </span>{/if}
            {/each}
        </div>
    {/each}
</details>
