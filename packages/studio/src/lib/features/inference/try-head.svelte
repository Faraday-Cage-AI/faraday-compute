<script lang="ts">
    import { label } from "./replay.ts";
    import { Button } from "#lib/components/ui/button/index.js";

    let {
        model,
        archive,
        predict,
    }: {
        model: string;
        archive: string;
        predict: (
            archive: string,
            example: Record<string, unknown>,
        ) => Promise<string>;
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
    async function submit(data: FormData) {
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
        Try {label(model)} on the operator CPU
    </summary>
    <form
        class="mt-3 grid gap-3"
        oninput={reset}
        onsubmit={(e) => {
            e.preventDefault();
            void submit(new FormData(e.currentTarget));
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
            <output class="font-mono text-sm font-semibold break-all">
                {output}
            </output>
            {#if error}<p role="alert" class="text-destructive">{error}</p>{/if}
        </div>
    </form>
</details>
