<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { managedMoney } from "./managed.ts";
    import type { RequestFit } from "./request-fit.ts";

    let {
        fit,
        count,
        disabled = false,
        recheck,
    }: {
        fit: RequestFit;
        count: number;
        disabled?: boolean;
        recheck: () => void;
    } = $props();
</script>

<div class="flex min-w-0 flex-col items-start gap-2 rounded-md border p-3">
    <p class="text-sm font-medium">
        Inference requests · {fit.serving_requests} of {count}
    </p>
    <p class="text-xs text-muted-foreground">
        {managedMoney(fit.total_hold_usd)} maximum with the same training and tests.
        {#if fit.serving_requests === 0}
            Save the model and stop the GPU after evaluation. Start inference
            later from Models.
        {/if}
    </p>
    <Button
        type="button"
        variant="outline"
        size="sm"
        class="h-auto max-w-full py-1.5 whitespace-normal"
        {disabled}
        onclick={recheck}
    >
        {#if fit.serving_requests === 0}
            Recheck without serving
        {:else}
            Use {fit.serving_requests}
            {fit.serving_requests === 1 ? "request" : "requests"} and recheck
        {/if}
    </Button>
</div>
