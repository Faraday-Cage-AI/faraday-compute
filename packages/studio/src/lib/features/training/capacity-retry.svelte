<script lang="ts">
    import { managedMoney } from "./managed.ts";
    import type { CapacityRetry } from "./capacity-retry.ts";

    let {
        offer,
        checked,
        disabled = false,
        onchange,
    }: {
        offer: CapacityRetry;
        checked: boolean;
        disabled?: boolean;
        onchange: (enabled: boolean) => void;
    } = $props();
</script>

<label class="flex items-start gap-3 rounded-lg border p-3 text-sm">
    <input
        type="checkbox"
        class="mt-1 size-4 shrink-0 accent-primary"
        {checked}
        {disabled}
        onchange={(event) => onchange(event.currentTarget.checked)}
    />
    <span class="grid gap-1">
        <span class="font-medium">
            {offer.workflow.serving_requests
                ? "Retry once if AWS has no serving GPU"
                : "Retry once if AWS has no evaluation GPU"}
        </span>
        <span class="text-muted-foreground">
            Reuse the saved weights and run the same tests.
            {#if offer.workflow.serving_requests}
                Only a passing model can serve requests.
            {:else}
                The GPU stops after evaluation. Inference stays off.
            {/if}
        </span>
        <span>
            Up to {managedMoney(offer.max_serving_usd)} extra if needed · {managedMoney(
                offer.workflow.limits_usd.combined,
            )} total limit with retry
        </span>
    </span>
</label>
