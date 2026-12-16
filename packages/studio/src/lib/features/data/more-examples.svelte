<script lang="ts">
    import { untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    let {
        count,
        disabled,
        append,
    }: {
        count: number;
        disabled: boolean;
        append: (n: number) => Promise<void>;
    } = $props();
    const room = $derived(1000 - count);
    let amount = $state(untrack(() => Math.min(50, room)));
    const valid = $derived(
        Number.isInteger(amount) && amount >= 1 && amount <= room,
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
                min={1}
                max={room}
                step={1}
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
                : "Add 1 to " + room + " rows"}
        </span>
    </div>
{:else}
    <p class="text-xs text-muted-foreground">
        1,000 rows · This dataset is full.
    </p>
{/if}
