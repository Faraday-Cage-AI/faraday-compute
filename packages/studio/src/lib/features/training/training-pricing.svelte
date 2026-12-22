<script lang="ts">
    import { managedMoney } from "./managed.ts";
    import { stageDuration } from "./stage-budget.ts";
    import { acceleratorLabel } from "./gpu.ts";
    import type { TrainingPricing } from "./training-pricing.ts";

    let {
        pricing,
        requests,
        reviewed,
    }: {
        pricing: TrainingPricing;
        requests: number;
        reviewed?: string;
    } = $props();
    const stages = $derived([
        {
            title: "Training",
            seconds: pricing.training_seconds,
            rows: pricing.training,
        },
        {
            title: requests ? "Evaluation and serving" : "Evaluation",
            seconds: pricing.serving_seconds,
            rows: pricing.serving,
        },
    ]);
</script>

<details class="min-w-0 rounded-lg border bg-card text-sm">
    <summary
        class="cursor-pointer px-3 py-2 font-medium [overflow-wrap:anywhere]"
    >
        Compute estimate · <span class="tabular-nums">
            {pricing.lowest_compute_usd === pricing.highest_compute_usd
                ? managedMoney(pricing.lowest_compute_usd)
                : [pricing.lowest_compute_usd, pricing.highest_compute_usd]
                      .map((amount) => managedMoney(amount))
                      .join(" – ")}
        </span>
        <span class="block pt-0.5 text-xs font-normal text-muted-foreground">
            Full time limits before credits. Requests and storage are separate.
        </span>
    </summary>
    <div class="grid gap-3 border-t p-3 text-xs [overflow-wrap:anywhere]">
        {#each stages as stage (stage.title)}
            {#if stage.rows.length}
                <div>
                    <p class="pb-1 font-medium">
                        {stage.title} · {stageDuration(
                            stage.seconds,
                        )}{pricing.cleanup_seconds
                            ? ` + ${stageDuration(pricing.cleanup_seconds)} cleanup`
                            : ""}
                    </p>
                    {#each stage.rows as row (row.instance_type)}
                        <div
                            class="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5 border-t py-1.5 tabular-nums"
                        >
                            <span class="text-muted-foreground">
                                {#if row.instance_type}{acceleratorLabel(
                                        row.instance_type,
                                    )} · {row.instance_type}{:else}Cluster{/if} ·
                                {managedMoney(row.hourly_usd)}/h
                            </span>
                            <span class="font-medium">
                                {managedMoney(row.full_stage_usd)}
                            </span>
                        </div>
                    {/each}
                </div>
            {/if}
        {/each}
        <p class="text-muted-foreground">
            {#if pricing.training.length > 1}Each stage tries the lowest rate
                first. Availability can change.{/if}
            {#if Number(pricing.overhead_usd)}Training includes a one-time {managedMoney(
                    pricing.overhead_usd,
                )} fee.{/if}
            The budget hold uses the approved ceiling. Actual usage can cost less.
            {#if reviewed}Rates reviewed {reviewed}.{/if}
        </p>
    </div>
</details>
