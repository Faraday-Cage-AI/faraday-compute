<script lang="ts">
    import { managedMoney } from "./managed.ts";
    import type { ManagedRun } from "./types.ts";

    type Traffic = NonNullable<
        NonNullable<ManagedRun["inference_cost"]>["traffic"]
    >;
    let { traffic }: { traffic: Traffic } = $props();
    const outside = $derived(
        traffic.session_seconds && traffic.request_seconds != null
            ? (1 - traffic.request_seconds / traffic.session_seconds) * 100
            : undefined,
    );
    const seconds = (value: number) =>
        value < 0.001
            ? "<0.001 s"
            : value.toLocaleString(undefined, { maximumFractionDigits: 3 }) +
              " s";
    const amount = (value: string) =>
        Number(value) > 0 && Number(value) < 0.000001
            ? "<$0.000001"
            : managedMoney(value);
</script>

<section
    aria-label="Delivered replies"
    class="flex flex-col gap-2 rounded-lg border p-3 text-sm wrap-anywhere tabular-nums"
>
    <div class="flex flex-wrap items-baseline justify-between gap-1">
        <h4 class="font-medium">Delivered replies</h4>
        <span class="text-xs text-muted-foreground">
            {traffic.completed.toLocaleString()} of {traffic.requests.toLocaleString()}
            {traffic.requests === 1 ? "request" : "requests"}
            {#if traffic.prompt_tokens != null && traffic.completion_tokens != null}
                · {traffic.prompt_tokens.toLocaleString()} tokens in · {traffic.completion_tokens.toLocaleString()}
                out
            {/if}
        </span>
    </div>

    <div class="grid gap-3 sm:grid-cols-2">
        <div>
            <div class="text-xs text-muted-foreground">
                Full session · {traffic.basis === "recorded"
                    ? "Recorded"
                    : traffic.basis === "estimated"
                      ? "Estimated"
                      : "Rate unavailable"}
            </div>
            <div class="font-medium">
                {#if traffic.session_usd != null}
                    {amount(traffic.session_usd)}{traffic.session_seconds !=
                    null
                        ? " · "
                        : ""}
                {/if}
                {#if traffic.session_seconds != null}
                    {seconds(traffic.session_seconds)}
                {/if}
            </div>
            {#if traffic.usd_per_million != null}
                <div>{amount(traffic.usd_per_million)} per 1M tokens</div>
            {/if}
            {#if traffic.usd_per_1000_completed != null}
                <div class="text-xs text-muted-foreground">
                    {amount(traffic.usd_per_1000_completed)} per 1,000 replies
                </div>
            {/if}
        </div>
        {#if traffic.request_seconds != null}
            <div>
                <div class="text-xs text-muted-foreground">
                    Requests open{traffic.request_estimated_usd != null
                        ? " · Estimated"
                        : ""}
                </div>
                <div class="font-medium">
                    {#if traffic.request_estimated_usd != null}
                        {amount(traffic.request_estimated_usd)} ·
                    {/if}
                    {seconds(traffic.request_seconds)}
                </div>
                {#if traffic.request_estimated_usd_per_million != null}
                    <div>
                        {amount(traffic.request_estimated_usd_per_million)} per 1M
                        tokens
                    </div>
                {/if}
                {#if outside != null}
                    <div class="text-xs text-muted-foreground">
                        {outside.toLocaleString(undefined, {
                            maximumFractionDigits: 1,
                        })}% of time outside requests
                    </div>
                {/if}
            </div>
        {/if}
    </div>
    <p class="text-xs text-muted-foreground">
        The session includes startup, evaluation, idle time and cleanup.
        {#if traffic.request_seconds != null}
            Request time is part of that total. Overlapping requests count once,
            including failed attempts.
        {/if}
        {#if traffic.completed && traffic.prompt_tokens == null}
            Some token counts are missing.
        {:else if traffic.basis === "unpriced"}
            A reviewed hourly rate or recorded charge is needed to show cost.
        {:else if traffic.usd_per_million != null}
            Rates use only input and output tokens from completed requests.
        {/if}
        {#if traffic.shadow_requests}
            Shadow requests excluded from replies and request time ({traffic.shadow_requests.toLocaleString()}).
        {/if}
    </p>
</section>
