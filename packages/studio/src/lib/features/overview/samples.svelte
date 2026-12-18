<script lang="ts">
    import ChevronDown from "@lucide/svelte/icons/chevron-down";
    import Sheet from "@lucide/svelte/icons/sheet";
    import Boxes from "@lucide/svelte/icons/boxes";
    import Split from "@lucide/svelte/icons/split";
    import OrderPreview from "./order-preview.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { stockRecipe } from "#lib/features/data/synthetic.ts";

    let {
        edit,
        preview,
        excluded = $bindable(),
        toggle,
    }: {
        preview: boolean;
        excluded: boolean;
        toggle: () => void;
        edit: (
            start: "orders" | "sample" | "generate",
            options?: { repair: number },
        ) => Promise<void>;
    } = $props();
    const samples = [
        {
            id: "orders",
            icon: Sheet,
            name: "Orders.csv",
            detail: "65 rows",
            action: "Review messy orders",
        },
        {
            id: "sample",
            icon: Boxes,
            name: "Stock decisions",
            detail: stockRecipe.count + " examples",
            action: "",
        },
        {
            id: "generate",
            icon: Split,
            name: "Generate synthetic data",
            detail: "Custom rule",
            action: "",
        },
    ] as const;
</script>

<section aria-labelledby="samples-title">
    <div
        class="flex flex-wrap items-center gap-x-3 gap-y-1"
        class:mb-2={preview}
    >
        <h2
            id="samples-title"
            class="mr-auto text-[1.08rem] font-medium tracking-[-.015em]"
        >
            <button
                type="button"
                class="inline-flex min-h-9 cursor-pointer items-center gap-1.5 rounded-sm hover:text-primary"
                aria-expanded={preview}
                onclick={toggle}
            >
                Examples
                <ChevronDown
                    class={[
                        "size-4 text-muted-foreground motion-safe:transition-transform",
                        !preview && "-rotate-90",
                    ]}
                />
            </button>
        </h2>
        <div class="flex flex-wrap items-center gap-1">
            {#each samples.slice(preview ? 1 : 0) as sample (sample.id)}
                {@const Icon = sample.icon}
                <ActionButton
                    data-quick={sample.id}
                    action={() => edit(sample.id)}
                    aria-label={[sample.action, sample.name, sample.detail]
                        .filter(Boolean)
                        .join(" · ")}
                    variant="ghost"
                    size="sm"
                    class="rounded-full px-2 text-muted-foreground max-sm:px-1"
                >
                    <Icon data-icon="inline-start" class="size-4" />
                    <span class={[sample.id === "generate" && "max-sm:hidden"]}>
                        {sample.name}
                    </span>
                    {#if sample.id === "generate"}<span class="sm:hidden">
                            Generate
                        </span>{/if}
                </ActionButton>
            {/each}
        </div>
    </div>
    {#if preview}<OrderPreview
            bind:excluded
            open={() => edit("orders")}
            fix={(row) => edit("orders", { repair: row })}
        />{/if}
</section>
