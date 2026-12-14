<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { refreshInference } from "../inference/state.ts";
    import type { ManagedRun } from "./types.ts";
    import {
        checkOrder,
        orderEndpoint,
        type OrderStatus,
    } from "./order-check.ts";

    let { run }: { run: ManagedRun } = $props();
    const studio = useStudio();
    let result = $state<Awaited<ReturnType<typeof checkOrder>> | null>(null);
    let stage = $state(""),
        issue = $state("");
    let alive = true;
    onDestroy(() => {
        alive = false;
    });

    async function tryOrder(status: OrderStatus) {
        if (stage || studio.inference.pending || !studio.requireConnection())
            return;
        const epoch = studio.epoch;
        const model = orderEndpoint(run);
        const current = () =>
            alive &&
            studio.connected &&
            studio.epoch === epoch &&
            !!model &&
            model === orderEndpoint(run);
        if (!current()) return;
        const order = "ord-" + (176 + Math.floor(Math.random() * 9824));
        issue = "";
        result = null;
        stage = "Looking up " + order + "…";
        try {
            const reply = await checkOrder(
                studio.api.bind(studio),
                run,
                order,
                status,
                current,
                () => {
                    stage = "Order found. Reading the answer…";
                },
            );
            if (current()) result = reply;
        } catch (error) {
            if (current())
                issue =
                    error instanceof Error
                        ? error.message
                        : "Check the request history before trying again.";
        } finally {
            stage = "";
            if (studio.connected && studio.epoch === epoch)
                void refreshInference(studio).catch(() => {});
        }
    }
</script>

<section
    aria-label="Check a new order"
    class="flex flex-col gap-3 rounded-xl border bg-card p-4 text-sm"
>
    <div>
        <h3 class="font-medium">Check a new order</h3>
        <p class="mt-1 text-muted-foreground">
            Pick a synthetic order status. The model has to look it up and
            return it.
        </p>
    </div>
    <div class="flex flex-wrap items-center gap-2">
        {#each ["hold", "release"] as status (status)}
            <Button
                size="sm"
                variant="outline"
                disabled={!!stage || studio.inference.pending}
                onclick={() => tryOrder(status === "hold" ? "hold" : "release")}
            >
                {status === "hold" ? "Test hold" : "Test release"}
            </Button>
        {/each}
        <span class="text-xs text-muted-foreground">
            2 live requests · Current GPU
        </span>
    </div>
    <div aria-live="polite">
        {#if issue}<p role="alert" class="text-destructive">{issue}</p>
        {:else if stage}{stage}
        {:else if result}
            <div class="flex flex-col gap-2 border-t pt-3">
                <div class="flex items-center justify-between gap-2">
                    <strong
                        class={result.passed
                            ? "text-primary"
                            : "text-destructive"}
                    >
                        {result.passed ? "Passed" : "Incorrect answer"} · {result.order}
                    </strong><span class="tabular-nums">
                        {(result.elapsed / 1000).toFixed(2)} s total
                    </span>
                </div>
                <div class="grid grid-cols-2 gap-2">
                    <div class="rounded-lg bg-muted p-3">
                        <p class="text-xs text-muted-foreground">
                            Order lookup
                        </p>
                        <strong>{result.status}</strong>
                    </div>
                    <div class="rounded-lg bg-primary/5 p-3">
                        <p class="text-xs text-muted-foreground">
                            Model answer
                        </p>
                        <strong class="break-all">{result.answer}</strong>
                    </div>
                </div>
                <details>
                    <summary
                        class="cursor-pointer text-xs text-muted-foreground"
                    >
                        API response and request IDs
                    </summary>
                    <pre
                        class="mt-2 overflow-auto rounded-lg bg-muted p-3 text-xs">{JSON.stringify(
                            { final: result.answer },
                        )}</pre>
                    <div
                        class="mt-2 flex flex-col gap-1 font-mono text-xs break-all"
                    >
                        {#each result.receipts as receipt, i (receipt)}<span>
                                {i === 0 ? "Lookup" : "Answer"} · {receipt}
                            </span>{/each}
                    </div>
                </details>
            </div>
        {/if}
    </div>
</section>
