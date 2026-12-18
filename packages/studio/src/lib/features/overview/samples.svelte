<script lang="ts">
    import ChevronRight from "@lucide/svelte/icons/chevron-right";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { stockRecipe } from "#lib/features/data/synthetic.ts";

    let {
        edit,
    }: { edit: (start: "orders" | "sample" | "generate") => Promise<void> } =
        $props();
    const samples = [
        {
            id: "orders",
            name: "Orders.csv",
            detail: "65 rows",
            action: "Review messy orders",
        },
        {
            id: "sample",
            name: "Stock decisions",
            detail: stockRecipe.count + " examples",
            action: "",
        },
        {
            id: "generate",
            name: "Generate synthetic data",
            detail: "Custom rule",
            action: "",
        },
    ] as const;
</script>

<section aria-labelledby="samples-title">
    <h2
        id="samples-title"
        class="mb-3 text-[1.28rem] font-semibold tracking-[-.025em]"
    >
        Examples
    </h2>
    <div class="@container">
        <div
            class="grid divide-y divide-border/75 @min-[48rem]:grid-cols-3 @min-[48rem]:divide-x @min-[48rem]:divide-y-0"
        >
            {#each samples as sample (sample.id)}
                <ActionButton
                    data-quick={sample.id}
                    action={() => edit(sample.id)}
                    aria-label={[sample.action, sample.name, sample.detail]
                        .filter(Boolean)
                        .join(" · ")}
                    variant="ghost"
                    class="group h-auto min-w-0 justify-start gap-3 rounded-none px-1 py-3 text-left whitespace-normal hover:rounded-lg @min-[48rem]:px-4 @min-[48rem]:py-2"
                >
                    <svg
                        viewBox="0 0 32 36"
                        fill="none"
                        aria-hidden="true"
                        class="size-10 shrink-0 motion-safe:transition-transform motion-safe:group-hover:-translate-y-0.5"
                    >
                        {#if sample.id === "generate"}
                            <g stroke="#465ecd" stroke-width="1.55">
                                <path
                                    d="M7 18C16 18 12 8 23 8M7 18H23M7 18C16 18 12 28 23 28"
                                />
                                <circle cx="5" cy="18" r="3" fill="#465ecd" />
                                {#each [8, 18, 28] as cy (cy)}
                                    <circle cx="26" {cy} r="3" fill="#f2f5ff" />
                                {/each}
                            </g>
                        {:else}
                            <path
                                d="M4 4a2 2 0 0 1 2-2h14l8 8v22a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2Z"
                                fill="white"
                                stroke="#c9cbd0"
                            />
                            <path
                                d="M20 2v6a2 2 0 0 0 2 2h6"
                                fill="#f2f3f5"
                                stroke="#c9cbd0"
                            />
                            {#if sample.id === "orders"}
                                <rect
                                    x="8"
                                    y="14"
                                    width="16"
                                    height="13"
                                    rx="1"
                                    fill="#ebf7f1"
                                    stroke="#468363"
                                />
                                <path
                                    d="M8 17h16M8 21h16M13 17v10"
                                    stroke="#468363"
                                />
                                <path
                                    d="M8 15.5h16"
                                    stroke="#468363"
                                    stroke-width="3"
                                />
                            {:else}
                                <path
                                    d="M10 26v-4m6 4V14m6 12v-8"
                                    stroke="#bd7526"
                                    stroke-width="3.5"
                                    stroke-linecap="round"
                                />
                            {/if}
                        {/if}
                    </svg>
                    <span class="flex min-w-0 flex-1 flex-col gap-0.5">
                        <span
                            class="text-[1.025rem] font-medium tracking-[-.01em]"
                        >
                            {sample.name}
                        </span>
                        <span
                            class="text-[.93rem] font-normal text-muted-foreground"
                        >
                            {sample.detail}
                        </span>
                    </span>
                    <ChevronRight
                        class="size-4 text-muted-foreground/65 motion-safe:transition-transform motion-safe:group-hover:translate-x-0.5 @min-[48rem]:hidden"
                    />
                </ActionButton>
            {/each}
        </div>
    </div>
</section>
