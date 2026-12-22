<script lang="ts">
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { managedMoney } from "./managed.ts";
    import type { ManagedComputeRate } from "./types.ts";

    let {
        connected = false,
        rate,
    }: { connected?: boolean; rate?: ManagedComputeRate } = $props();
    const studio = useStudio();
    const profile = $derived(connected ? "./customer.json" : "./profile.json");
    const make = $derived(
        `faraday managed rates ${profile} --template ./rates.json`,
    );
    const check = $derived(
        `export FARADAY_SAGEMAKER_RATES="$PWD/rates.json"\nfaraday managed rates ${profile}`,
    );
    const prices = $derived(rate?.gpu_rates);
</script>

{#snippet command(label: string, code: string)}
    <div class="flex flex-wrap items-center justify-between gap-1">
        <span>{label}</span>
        <ActionButton
            size="sm"
            variant="outline"
            action={() => copyText(studio, code, "Command copied.")}
        >
            Copy {label.toLowerCase()}
        </ActionButton>
    </div>
    <CodeBlock class="break-all whitespace-pre-wrap" {code} />
{/snippet}

<details class="min-w-0 rounded-md border px-3 py-2">
    <summary class="cursor-pointer font-medium">
        {prices
            ? "GPU prices loaded"
            : connected
              ? "GPU prices missing"
              : "Add GPU prices (optional)"}
    </summary>
    <div class="mt-3 flex min-w-0 flex-col gap-2">
        {#if prices}
            {#each Object.keys(prices.training) as instance (instance)}
                <p class="text-xs tabular-nums">
                    {instance} · Training {managedMoney(
                        prices.training[instance],
                    )}/h · Serving {managedMoney(prices.serving[instance])}/h
                </p>
            {/each}
            <p class="text-xs text-muted-foreground">
                {#if prices.reviewed_on}Reviewed {prices.reviewed_on}.{/if}
                Prices exclude credits. New jobs prefer lower hourly rates when capacity
                is available.
            </p>
        {:else}
            <p>
                {#if connected}
                    Requests and tokens are tracked. For cost estimates, add
                    hourly prices on the operator.
                {:else}
                    After editing profile.json, run this on the operator to list
                    your approved GPU types.
                {/if}
            </p>
            {@render command("Template", make)}
            <p>
                In rates.json, enter the review date and USD per hour for
                training and serving before credits.
            </p>
            {@render command("Price check", check)}
            <p class="text-xs text-muted-foreground">
                Mount rates.json read-only and set FARADAY_SAGEMAKER_RATES to
                its path at startup. New jobs prefer lower hourly rates. Budget
                holds still use the profile ceiling.
            </p>
        {/if}
    </div>
</details>
