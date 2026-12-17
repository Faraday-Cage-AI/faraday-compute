<script lang="ts">
    import { label } from "./replay.ts";
    import { Button } from "#lib/components/ui/button/index.js";

    let {
        model,
        variant,
        archive,
        predict,
        predictBatch,
    }: {
        model: string;
        variant?: string;
        archive: string;
        predict: (
            archive: string,
            example: Record<string, unknown>,
        ) => Promise<string>;
        predictBatch?: (
            archive: string,
            examples: Record<string, unknown>[],
        ) => Promise<string[]>;
    } = $props();

    type Input = [string, string, number | string[]];
    const forms: Record<string, { title: string; inputs: Input[] }> = {
        release: {
            title: "Release an order",
            inputs: [
                ["stock", "In stock", 120],
                ["reserved", "Reserved", 33],
                ["order", "Order quantity", 89],
                ["qa", "QA grade", ["A", "B", "C", "D"]],
            ],
        },
        available: {
            title: "Check availability",
            inputs: [
                ["available", "Available", 87],
                ["required", "Required", 89],
            ],
        },
        lookup: {
            title: "Find inventory",
            inputs: [
                [
                    "first",
                    "First item",
                    ["SKU-21000-1", "SKU-41000-2", "SKU-61000-3"],
                ],
                [
                    "second",
                    "Second item",
                    ["SKU-61000-3", "SKU-21000-1", "SKU-41000-2"],
                ],
                ["SKU-21000-1", "SKU-21000-1", 60],
                ["SKU-41000-2", "SKU-41000-2", 24],
                ["SKU-61000-3", "SKU-61000-3", 205],
            ],
        },
        build: {
            title: "Check a code release",
            inputs: [
                ["review", "Review", ["approved", "pending"]],
                ["failures", "Failed tests", 0],
                ["coverage_bp", "Coverage (bp)", 9400],
                ["minimum_bp", "Minimum (bp)", 9000],
            ],
        },
        freight: {
            title: "Check a load",
            inputs: [
                ["lane", "Lane", ["cleared", "restricted"]],
                ["limit_kg", "Limit (kg)", 8200],
                ["tare_kg", "Tare (kg)", 2600],
                ["count", "Items", 78],
                ["kg_each", "kg per item", 71],
            ],
        },
        quality: {
            title: "Inspect a part",
            inputs: [
                ["nominal_um", "Nominal (µm)", 25000],
                ["measured_um", "Measured (µm)", 25098],
                ["tolerance_um", "Tolerance (µm)", 100],
                ["certificate", "Certificate", ["A", "B", "C"]],
            ],
        },
        support: {
            title: "Escalate a ticket",
            inputs: [
                ["state", "Ticket", ["open", "closed", "paused"]],
                ["created_min", "Created (min)", 1000],
                ["now_min", "Now (min)", 1240],
                ["sla_min", "SLA (min)", 240],
            ],
        },
    };
    let task = $state("release"),
        output = $state(""),
        error = $state(""),
        busy = $state(false);
    const field =
        "mt-1 block h-9 w-full min-w-0 rounded-md border border-input bg-background px-2 text-sm text-foreground";
    let version = 0;
    function reset() {
        ++version;
        output = "";
        error = "";
    }
    type Sample = Record<string, unknown>;
    let queue = $state<
        { id: number; sample: Sample; title: string; fields: string }[]
    >([]);
    let results = $state<string[]>([]);
    let batchError = $state("");
    let nextId = 0;
    function remove(id: number) {
        if (busy) return;
        queue = queue.filter((x) => x.id !== id);
        results = [];
        batchError = "";
    }
    async function runBatch() {
        if (busy || !predictBatch || !queue.length) return;
        busy = true;
        batchError = "";
        results = [];
        try {
            results = await predictBatch(
                archive,
                queue.map((x) => x.sample),
            );
        } catch {
            batchError =
                "Batch failed. Check the checkpoint and queued examples.";
        } finally {
            busy = false;
        }
    }
    async function submit(data: FormData, add: boolean) {
        if (busy) return;
        reset();
        const current = version;
        const sample: Record<string, unknown> = { task };
        const stock: Record<string, number> = {};
        for (const [key, , value] of forms[task].inputs) {
            if (key.startsWith("SKU-")) stock[key] = Number(data.get(key));
            else
                sample[key] =
                    typeof value === "number"
                        ? Number(data.get(key))
                        : String(data.get(key));
        }
        if (task === "lookup") {
            if (sample.first === sample.second) {
                error = "Choose two different items.";
                return;
            }
            sample.stock = stock;
        }
        if (
            task === "support" &&
            Number(sample.now_min) < Number(sample.created_min)
        ) {
            error = "Now must be at or after the creation time.";
            return;
        }
        if (add) {
            if (!predictBatch || queue.length >= 32) return;
            const fields = forms[task].inputs
                .map(([key, title]) => title + " " + data.get(key))
                .join(" · ");
            queue.push({
                id: ++nextId,
                title: forms[task].title,
                sample,
                fields,
            });
            batchError = "";
            results = [];
            return;
        }
        busy = true;
        try {
            const result = await predict(archive, sample);
            if (current === version) output = result;
        } catch {
            if (current === version)
                error =
                    "Couldn’t run this example. Check the installed model and try again.";
        } finally {
            busy = false;
        }
    }
</script>

<details class="rounded-lg border p-3">
    <summary class="cursor-pointer font-semibold">
        Try {label(model)}{variant ? " · " + variant : ""} on the operator CPU
    </summary>
    <form
        class="mt-3 grid gap-3"
        oninput={reset}
        onsubmit={(e) => {
            e.preventDefault();
            void submit(
                new FormData(e.currentTarget),
                e.submitter?.getAttribute("value") === "add",
            );
        }}
    >
        <div class="flex flex-wrap items-end gap-3">
            <label class="min-w-48 grow">
                Synthetic example
                <select class={field} bind:value={task} onchange={reset}>
                    {#each Object.entries(forms) as [key, form] (key)}
                        <option value={key}>{form.title}</option>
                    {/each}
                </select>
            </label>
            <p class="pb-2 text-muted-foreground">
                No paid calls. Nothing is saved or sent to a business system.
            </p>
        </div>
        <div class="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
            {#each forms[task].inputs as [name, title, value] (task + name)}
                <label>
                    {title}
                    {#if typeof value === "number"}
                        <input
                            class={field}
                            {name}
                            type="number"
                            min="0"
                            max={name.endsWith("_bp") ? 10000 : 1000000000}
                            step="1"
                            required
                            {value}
                        />
                    {:else}
                        <select {name} class={field} onchange={reset}>
                            {#each value as choice (choice)}<option>
                                    {choice}
                                </option>{/each}
                        </select>
                    {/if}
                </label>
            {/each}
        </div>
        <div class="flex flex-wrap items-center gap-3">
            <Button type="submit" size="sm" disabled={busy}>
                {busy ? "Running…" : "Run example"}
            </Button>
            {#if predictBatch}
                <Button
                    type="submit"
                    variant="outline"
                    size="sm"
                    value="add"
                    disabled={busy || queue.length >= 32}
                >
                    Add to batch
                </Button>
            {/if}
            <output class="font-mono text-sm font-semibold break-all">
                {output}
            </output>
            {#if error}<p role="alert" class="text-destructive">{error}</p>{/if}
        </div>
    </form>
    {#if queue.length}
        <div class="mt-3 border-t pt-3">
            <div class="flex items-center justify-between gap-2">
                <span class="text-muted-foreground">
                    Batch · {queue.length} / 32
                </span>
                <Button
                    type="button"
                    size="sm"
                    disabled={busy}
                    onclick={runBatch}
                >
                    Run batch
                </Button>
            </div>
            <ol
                class="mt-2 max-h-64 divide-y overflow-auto"
                aria-label="Queued examples"
            >
                {#each queue as item, i (item.id)}
                    <li class="flex flex-wrap items-center gap-2 py-2">
                        <div class="min-w-32 flex-1">
                            <div class="font-medium">{i + 1}. {item.title}</div>
                            <div
                                class="text-xs whitespace-normal text-muted-foreground"
                            >
                                {item.fields}
                            </div>
                        </div>
                        <output
                            class="font-mono text-sm font-semibold break-all"
                        >
                            {results[i] ?? ""}
                        </output>
                        <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            aria-label={"Remove example " + (i + 1)}
                            disabled={busy}
                            onclick={() => remove(item.id)}
                        >
                            Remove
                        </Button>
                    </li>
                {/each}
            </ol>
            {#if batchError}<p role="alert" class="text-destructive">
                    {batchError}
                </p>{/if}
        </div>
    {/if}
</details>
