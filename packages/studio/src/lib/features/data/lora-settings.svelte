<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { loraFields, type LoRASettings } from "./lora-settings.ts";

    let {
        edits,
        defaultSteps,
        disabled,
        issue,
        change,
    }: {
        edits: LoRASettings;
        defaultSteps: number;
        disabled: boolean;
        issue: string;
        change: (edits: LoRASettings) => void;
    } = $props();
    const values = $derived({
        max_steps: defaultSteps,
        batch_size: 1,
        gradient_accumulation_steps: 2,
        lora_rank: 16,
        ...edits,
    });
    const custom = $derived(Object.keys(edits).length > 0);
</script>

<details class="mt-4 rounded-lg border text-sm">
    <summary class="cursor-pointer px-3 py-2">
        LoRA settings
        <span class="ml-2 text-xs text-muted-foreground">
            {#if issue}Check values{:else if custom}{values.max_steps} steps · batch
                {values.batch_size} · accumulate {values.gradient_accumulation_steps}
                · rank {values.lora_rank}{:else}Workspace defaults{/if}
        </span>
    </summary>
    <div class="grid gap-3 px-3 py-2 sm:grid-cols-2 lg:grid-cols-4">
        {#each loraFields as { key, label, max } (key)}
            <label>
                {label}<input
                    type="number"
                    min="1"
                    {max}
                    step="1"
                    required
                    {disabled}
                    value={values[key]}
                    class="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                    oninput={(e) =>
                        change({
                            ...edits,
                            [key]: e.currentTarget.valueAsNumber,
                        })}
                />
            </label>
        {/each}
    </div>
    <div class="flex flex-wrap items-center justify-between gap-2 px-3 pb-3">
        {#if !issue}<span class="text-xs text-muted-foreground">
                {values.batch_size * values.gradient_accumulation_steps} examples
                per step per device. Larger batches need more memory.
            </span>{/if}
        {#if custom}<Button
                size="sm"
                variant="outline"
                {disabled}
                onclick={() => change({})}
            >
                Reset to defaults
            </Button>{/if}
    </div>
</details>
{#if issue}<p class="mt-2 text-sm text-destructive" role="alert">
        {issue}
    </p>{/if}
