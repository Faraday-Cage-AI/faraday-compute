<script lang="ts">
    import { Input } from "#lib/components/ui/input/index.js";
    import { gib, storageReport } from "./storage.ts";
    import type { TrainedModel } from "./types.ts";

    let {
        models,
        partial = false,
    }: { models: TrainedModel[]; partial?: boolean } = $props();

    const validRate = /^(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?$/;
    const money = new Intl.NumberFormat("en-US", {
        style: "currency",
        currency: "USD",
        maximumFractionDigits: 4,
    });
    const volume = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
    let custom = $state("");

    const { rows, groups } = $derived(storageReport(models));
    const standard = $derived(
        rows.every((r) => r.rate === rows[0]?.rate)
            ? (rows[0]?.rate ?? "")
            : "",
    );
    const input = $derived(custom.trim() || standard);
    const rate = $derived(validRate.test(input) ? Number(input) : null);

    function size(bytes: number) {
        if (bytes >= gib) return volume.format(bytes / gib) + " GiB";
        if (bytes >= 2 ** 20) return volume.format(bytes / 2 ** 20) + " MiB";
        if (bytes >= 1024) return volume.format(bytes / 1024) + " KiB";
        return bytes + " B";
    }

    function total(items: typeof rows) {
        return items.reduce((sum, row) => sum + row.size, 0);
    }

    function estimate(bytes: number) {
        if (rate === null) return "";
        const amount = (bytes / gib) * rate;
        return amount > 0 && amount < 0.0001
            ? "<$0.0001"
            : money.format(amount);
    }
</script>

{#if rows.length}
    <details class="min-w-0 text-sm">
        <summary class="cursor-pointer py-1">
            Archive storage
            <span class="ml-1 text-xs text-muted-foreground">
                {size(total(rows))} · {rows.length} of {models.length} shown
            </span>
        </summary>
        <div class="mt-2 flex flex-col gap-3 rounded-lg border p-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
                <label class="flex flex-wrap items-center gap-2 text-xs">
                    USD per GiB-month
                    <Input
                        class="w-32"
                        inputmode="decimal"
                        maxlength={13}
                        bind:value={custom}
                        placeholder={standard || "Enter rate"}
                        aria-invalid={!!input && rate === null}
                    />
                </label>
                {#if input && rate === null}
                    <span role="alert" class="text-xs text-destructive">
                        Use a nonnegative rate under 10,000 with up to 8 decimal
                        places.
                    </span>
                {:else if rate !== null}
                    <span class="font-medium tabular-nums" aria-live="polite">
                        {estimate(total(rows))} per month
                    </span>
                {/if}
            </div>
            <p class="text-xs text-muted-foreground">
                {partial ? "Only the loaded results are counted. " : ""}One
                serving archive per model, measured when saved. Estimates
                exclude GPU time, private steps and missing receipts.
            </p>
            {#each groups as [project, items] (project)}
                <section class="min-w-0" aria-label={project + " archives"}>
                    <div
                        class="flex flex-wrap justify-between gap-2 border-b pb-2 text-sm font-medium"
                    >
                        <span class="min-w-0 [overflow-wrap:anywhere]">
                            {project}
                        </span>
                        <span class="tabular-nums">
                            {size(total(items))}{rate !== null
                                ? " · " + estimate(total(items)) + "/mo"
                                : ""}
                        </span>
                    </div>
                    {#each items as item (item.id)}
                        <div
                            class="flex flex-wrap justify-between gap-2 pt-2 text-xs"
                        >
                            <span class="min-w-0 [overflow-wrap:anywhere]">
                                {item.name}
                                <span class="font-mono text-muted-foreground">
                                    {item.id.slice(0, 8)}
                                </span>
                            </span>
                            <span class="tabular-nums">
                                {size(item.size)}{rate !== null
                                    ? " · " + estimate(item.size) + "/mo"
                                    : ""}
                            </span>
                        </div>
                    {/each}
                </section>
            {/each}
        </div>
    </details>
{/if}
