<script lang="ts">
    import UploadCloudIcon from "@lucide/svelte/icons/cloud-upload";
    import SheetIcon from "@lucide/svelte/icons/sheet";
    import BoxesIcon from "@lucide/svelte/icons/boxes";
    import MessagesIcon from "@lucide/svelte/icons/messages-square";
    import ArrowRightIcon from "@lucide/svelte/icons/arrow-right";
    import {
        practiceOrders,
        practiceStock,
        practiceFeedback,
    } from "./upload.ts";
    let {
        busy,
        feedback,
        pick,
        load,
    }: {
        busy: boolean;
        feedback: boolean;
        pick: (e: Event & { currentTarget: HTMLInputElement }) => void;
        load: (content: string, file: string, practice: boolean) => void;
    } = $props();

    const samples = [
        {
            label: "Try a messy sample",
            detail: "65 orders with duplicates and missing answers",
            icon: SheetIcon,
            file: "orders.csv",
            generate: practiceOrders,
        },
        {
            label: "Try stock decisions",
            detail: "Combine inventory fields into one input",
            icon: BoxesIcon,
            file: "stock.csv",
            generate: practiceStock,
        },
        {
            label: "Try feedback pairs",
            detail: "Learn from approved and rejected replies",
            icon: MessagesIcon,
            file: "routing.json",
            generate: practiceFeedback,
        },
    ];
</script>

<p class="mt-1 text-sm text-muted-foreground">
    Start with inputs and approved answers. Review the cleaned rows before
    anything leaves your browser.
</p>
<label
    class="group relative mt-6 flex min-h-52 flex-col items-center justify-center rounded-xl border-2 border-dashed border-primary/25 bg-primary/[0.025] p-6 text-center transition-colors focus-within:ring-2 focus-within:ring-ring hover:border-primary/60 hover:bg-primary/5"
>
    <UploadCloudIcon class="mb-3 size-8 text-primary" strokeWidth={1.65} />
    <span class="text-base font-semibold">
        Drop a file here or <span class="text-primary group-hover:underline">
            browse
        </span>
    </span>
    <span class="mt-1 text-sm text-muted-foreground">
        CSV, TSV, JSON or JSONL · 1 MiB · 1,000 rows
    </span>
    <input
        id="training-export"
        type="file"
        aria-label="CSV, TSV, JSON or JSONL · 1 MiB · 1,000 rows"
        class="absolute inset-0 h-full w-full cursor-pointer opacity-0"
        accept=".csv,.tsv,.json,.jsonl,.ndjson"
        onchange={pick}
        disabled={busy}
    />
</label>
<h3 class="mt-6 mb-3 text-sm font-medium">Start with sample data</h3>
<div class={["grid gap-3 sm:grid-cols-2", feedback && "lg:grid-cols-3"]}>
    {#each samples.slice(0, feedback ? 3 : 2) as sample (sample.file)}
        {@const Icon = sample.icon}
        <button
            class="group flex cursor-pointer items-center gap-3 rounded-lg border p-4 text-left transition-colors hover:border-primary/50 hover:bg-muted/40 focus-visible:ring-2 focus-visible:ring-ring"
            type="button"
            aria-label={sample.label}
            disabled={busy}
            onclick={() => load(sample.generate(), sample.file, true)}
        >
            <Icon class="size-5 shrink-0 text-primary" />
            <span class="flex-1 text-sm">
                <span class="block font-medium">{sample.label}</span>
                <span class="mt-1 block text-xs text-muted-foreground">
                    {sample.detail}
                </span>
            </span>
            <ArrowRightIcon
                class="size-4 shrink-0 text-muted-foreground group-hover:text-primary"
            />
        </button>
    {/each}
</div>
