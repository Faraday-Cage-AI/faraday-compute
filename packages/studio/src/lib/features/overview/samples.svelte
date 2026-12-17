<script lang="ts">
    import Arrow from "@lucide/svelte/icons/arrow-up-right";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { stockRecipe } from "#lib/features/data/synthetic.ts";

    let {
        edit,
    }: { edit: (start: "orders" | "sample" | "generate") => Promise<void> } =
        $props();

    const samples = [
        {
            id: "orders",
            title: "Review messy orders",
            note: "65 rows · CSV",
        },
        {
            id: "sample",
            title: "Try " + stockRecipe.count + " examples",
            note: "Stock decisions",
        },
        {
            id: "generate",
            title: "Generate synthetic data",
            note: "Choose a rule",
        },
    ] as const;
</script>

<section aria-labelledby="samples-title">
    <div class="mb-4 flex flex-wrap items-center justify-between gap-2">
        <h2
            id="samples-title"
            class="text-[1.08rem] font-medium tracking-tight"
        >
            Try a sample
        </h2>
        <span class="text-xs text-muted-foreground">
            Synthetic data · No GPU needed
        </span>
    </div>
    <div class="grid gap-3 sm:grid-cols-3">
        {#each samples as sample (sample.id)}
            <ActionButton
                data-quick={sample.id}
                action={() => edit(sample.id)}
                variant="outline"
                class="group h-auto min-w-0 justify-start gap-3 overflow-hidden rounded-xl p-0 text-left shadow-none hover:border-input hover:bg-card sm:flex-col sm:items-stretch sm:gap-0"
            >
                <span class="preview {sample.id}" aria-hidden="true">
                    {#if sample.id === "orders"}
                        <span class="sheet">
                            <span class="row header">
                                <span>ID</span><span>Order</span><span>
                                    Answer
                                </span>
                            </span>
                            <span class="row">
                                <span>01</span><span>Active hold</span><span>
                                    hold
                                </span>
                            </span>
                            <span class="row">
                                <span>02</span><span>No hold</span><span>
                                    release
                                </span>
                            </span>
                            <span class="row duplicate">
                                <span>01</span><span>Active hold</span><span>
                                    hold
                                </span>
                            </span>
                        </span>
                    {:else if sample.id === "sample"}
                        <span class="slip back"></span>
                        <span class="slip">
                            <span class="flex justify-between">
                                <span>12 in stock</span><span
                                    class="text-success"
                                >
                                    ship
                                </span>
                            </span>
                            <span class="track">
                                <span
                                    class="block h-full w-2/3 rounded-full bg-success/75"
                                ></span>
                            </span>
                            <span class="flex justify-between">
                                <span>4 in stock</span><span
                                    class="text-warning"
                                >
                                    hold
                                </span>
                            </span>
                            <span class="track">
                                <span
                                    class="block h-full w-1/3 rounded-full bg-warning/70"
                                ></span>
                            </span>
                        </span>
                    {:else}
                        <svg
                            viewBox="0 0 180 82"
                            fill="none"
                            class="diagram size-auto"
                        >
                            <path
                                d="M43 41H65C90 41 70 18 97 18H130M65 41C90 41 70 64 97 64H130"
                                stroke="currentColor"
                                stroke-dasharray="3 3"
                                stroke-width="1.4"
                            />
                            <rect
                                x="16"
                                y="24"
                                width="34"
                                height="34"
                                rx="8"
                                fill="white"
                                stroke="currentColor"
                                stroke-opacity=".55"
                            />
                            <path
                                d="M26 36H40M26 41H40M26 46H34"
                                stroke="currentColor"
                                stroke-linecap="round"
                                stroke-width="1.5"
                            />
                            {#each [4, 50] as y (y)}
                                <rect
                                    x="116"
                                    {y}
                                    width="47"
                                    height="28"
                                    rx="6"
                                    fill="white"
                                    stroke="currentColor"
                                    stroke-opacity=".55"
                                />
                                <circle
                                    cx="126"
                                    cy={y + 14}
                                    r="3"
                                    fill="currentColor"
                                />
                                <path
                                    d={"M135 " + (y + 14) + "H154"}
                                    stroke="currentColor"
                                    stroke-width="2"
                                    stroke-linecap="round"
                                    opacity=".5"
                                />
                            {/each}
                        </svg>
                    {/if}
                </span>
                <span
                    class="flex min-w-0 flex-1 items-center justify-between gap-1 py-3 pr-3 whitespace-normal sm:px-4"
                >
                    <span>
                        <span class="block text-sm font-medium">
                            {sample.title}
                        </span>
                        <span
                            class="mt-0.5 block text-xs font-normal text-muted-foreground"
                        >
                            {sample.note}
                        </span>
                    </span>
                    <Arrow
                        class="shrink-0 text-muted-foreground group-hover:text-primary"
                    />
                </span>
            </ActionButton>
        {/each}
    </div>
</section>

<style>
    .preview {
        position: relative;
        display: grid;
        place-items: center;
        overflow: hidden;
        isolation: isolate;
        width: 5.5rem;
        align-self: stretch;
        background: #f3f4f0;
    }
    .sample {
        background: #f7f4ef;
    }
    .generate {
        background-color: #f1f3fc;
        background-image: radial-gradient(#324b9f22 0.75px, transparent 0.8px);
        background-size: 9px 9px;
    }
    .sheet,
    .slip,
    .diagram {
        position: absolute;
        width: 158px;
        color: var(--secondary-foreground);
        font: 9px/1.4 var(--font-sans);
        letter-spacing: 0.005em;
        transform: scale(0.39);
    }
    .sheet,
    .slip {
        background: white;
        border-radius: 7px;
        box-shadow:
            0 0 0 1px #2f30261a,
            0 4px 10px #222a3310;
        overflow: hidden;
    }
    .row {
        display: grid;
        grid-template-columns: 28px 1fr 52px;
        border-top: 1px solid #e5e8e5;
    }
    .row span {
        border-right: 1px solid #e5e8e5;
        padding: 4px 7px;
    }
    .header {
        border: 0;
        background: #e1eee6;
        color: #325941;
    }
    .duplicate {
        background: #fff5db;
    }
    .slip {
        display: grid;
        gap: 6px;
        width: 136px;
        padding: 10px 13px;
    }
    .track {
        background: #f0efed;
        height: 4px;
        border-radius: 10px;
    }
    .back {
        height: 72px;
        transform: rotate(-10deg) scale(0.39);
    }
    .diagram {
        color: var(--primary);
        width: 172px;
    }
    @media (min-width: 40rem) {
        .preview {
            width: 100%;
            height: clamp(7rem, 8vw, 9rem);
        }
        .sheet {
            transform: translateY(12px) rotate(-5deg);
        }
        .slip {
            transform: translate(5px, 4px) rotate(3deg);
        }
        .back {
            transform: translate(-5px, -1px) rotate(-6deg);
        }
        .diagram {
            transform: none;
        }
    }
    @media (prefers-reduced-motion: no-preference) and (min-width: 40rem) {
        .preview > * {
            transition:
                translate 210ms ease-out,
                rotate 210ms ease-out;
        }
        :global(button:is(:hover, :focus-visible)) .preview > * {
            translate: 0 -4px;
        }
        :global(button:is(:hover, :focus-visible)) .sheet {
            rotate: 4deg;
        }
        :global(button:is(:hover, :focus-visible)) .back {
            rotate: -4deg;
        }
    }
</style>
