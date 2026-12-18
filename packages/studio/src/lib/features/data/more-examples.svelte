<script lang="ts">
    import { untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    let {
        count,
        disabled,
        append,
        step = 1,
    }: {
        count: number;
        disabled: boolean;
        append: (n: number) => Promise<void>;
        step?: 1 | 4;
    } = $props();
    const room = $derived(1000 - count);
    let amount = $state(untrack(() => Math.min(step === 4 ? 48 : 50, room)));
    const valid = $derived(
        Number.isInteger(amount) &&
            amount >= step &&
            amount <= room &&
            amount % step === 0,
    );
    async function more() {
        if (!valid || disabled) return;
        await append(amount);
        amount = Math.min(amount, room);
    }
</script>

{#if room > 0}
    <div class="flex flex-wrap items-end gap-2 text-sm">
        <label>
            Rows to add
            <Input
                type="number"
                class="mt-1 w-28"
                min={step}
                max={room}
                {step}
                {disabled}
                bind:value={amount}
            />
        </label>
        <Button
            type="button"
            variant="outline"
            disabled={disabled || !valid}
            onclick={more}
        >
            Generate more
        </Button>
        <span class="pb-2 text-xs text-muted-foreground">
            {valid
                ? count + " → " + (count + amount) + " rows"
                : step === 4
                  ? "Add up to " + room + " rows in groups of four"
                  : "Add 1 to " + room + " rows"}
        </span>
    </div>
{:else}
    <p class="text-xs text-muted-foreground">
        1,000 rows · This dataset is full.
    </p>
{/if}
