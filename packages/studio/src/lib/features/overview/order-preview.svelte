<script lang="ts">
    import ArrowRight from "@lucide/svelte/icons/arrow-right";
    import ChevronLeft from "@lucide/svelte/icons/chevron-left";
    import ChevronRight from "@lucide/svelte/icons/chevron-right";
    import Sheet from "@lucide/svelte/icons/sheet";
    import { Button } from "#lib/components/ui/button/index.js";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import {
        cleanUpload,
        parseUpload,
        practiceOrders,
        suggest,
    } from "#lib/features/data/upload.ts";

    let {
        open,
        fix,
        excluded = $bindable(),
    }: {
        open: () => Promise<void>;
        fix: (row: number) => Promise<void>;
        excluded: boolean;
    } = $props();

    // Use exactly the file and mapping the reviewer will open. This preview
    // only reads the built-in synthetic fixture, never a workspace upload.
    const file = parseUpload(practiceOrders(), "orders.csv");
    const review = cleanUpload(file, suggest(file.columns), new Set());
    const skippedRows = new Set(review?.skipped.map((item) => item.row));
    const size = 5;
    let offset = $state(0);
    const rows = $derived((excluded ? review?.skipped : review?.rows) ?? []);

    function show(skipped: boolean) {
        if (excluded === skipped) return;
        excluded = skipped;
        offset = 0;
    }
</script>

{#if review}
    <div
        class="@container overflow-hidden rounded-2xl border bg-card shadow-[0_2px_5px_#1c233409]"
    >
        <div class="grid @min-[50rem]:grid-cols-[minmax(0,1fr)_17.5rem]">
            <div class="min-w-0">
                <div
                    class="flex min-h-14 flex-wrap items-center justify-between gap-2 px-4 py-2 sm:px-5"
                >
                    <h3 class="flex items-center gap-2 text-sm font-medium">
                        <Sheet class="size-4.5 text-success" />Orders.csv
                        <span class="font-normal text-muted-foreground">
                            · Synthetic
                        </span>
                    </h3>
                    <div
                        role="group"
                        aria-label="Sample rows"
                        class="flex items-center gap-1 text-sm"
                    >
                        {#each [false, true] as skipped (skipped)}
                            <button
                                type="button"
                                aria-pressed={skipped === excluded}
                                onclick={() => show(skipped)}
                                class="cursor-pointer rounded-full px-3 py-1.5 text-muted-foreground transition-colors hover:bg-muted aria-pressed:bg-secondary aria-pressed:font-medium aria-pressed:text-foreground"
                            >
                                {skipped ? "Excluded" : "Ready"}
                                <span class="ml-1 text-xs tabular-nums">
                                    {skipped
                                        ? review.skipped.length
                                        : review.rows.length}
                                </span>
                            </button>
                        {/each}
                    </div>
                </div>
                <table class="w-full table-fixed text-left text-sm">
                    <caption class="sr-only">
                        {excluded ? "Excluded" : "Ready"} sample orders
                    </caption>
                    <thead
                        class="border-y bg-muted/60 text-xs text-muted-foreground"
                    >
                        <tr>
                            <th
                                scope="col"
                                class="w-12 py-2 text-center font-medium sm:w-16"
                            >
                                Row
                            </th>
                            <th scope="col" class="px-3 font-medium">
                                {excluded ? "Reason" : "Question"}
                            </th>
                            <th
                                scope="col"
                                class="w-[26%] px-3 font-medium sm:w-36"
                            >
                                {excluded ? "Review" : "Answer"}
                            </th>
                        </tr>
                    </thead>
                    <tbody>
                        {#each rows.slice(offset, offset + size) as row (row.row)}
                            <tr
                                class="h-10.5 border-b border-border/70 hover:bg-muted/75"
                            >
                                <td
                                    class="text-center text-xs text-muted-foreground tabular-nums"
                                >
                                    {row.row}
                                </td>
                                {#if "reason" in row}
                                    <td class="px-3 py-2">
                                        {row.reason}
                                    </td>
                                    <td class="pl-2">
                                        <ActionButton
                                            data-repair-row={row.row}
                                            aria-label={"Fix row " + row.row}
                                            variant="ghost"
                                            size="sm"
                                            class="group gap-1 rounded-full text-primary hover:text-primary"
                                            action={() => fix(row.row)}
                                        >
                                            Fix <ArrowRight
                                                class="size-3.5 group-hover:translate-x-0.5 motion-safe:transition-transform"
                                            />
                                        </ActionButton>
                                    </td>
                                {:else}
                                    <td class="px-3 py-2 leading-snug">
                                        {row.prompt}
                                    </td>
                                    <td class="px-3">
                                        <span
                                            class="inline-flex items-center gap-1.5 text-sm"
                                        >
                                            <span
                                                class={[
                                                    "size-1.5 rounded-full",
                                                    row.answer === "hold"
                                                        ? "bg-amber-600"
                                                        : "bg-success",
                                                ]}
                                            ></span>{row.answer}
                                        </span>
                                    </td>
                                {/if}
                            </tr>
                        {/each}
                    </tbody>
                </table>
                <div
                    class="flex min-h-12 items-center justify-between gap-1 px-4 text-xs text-muted-foreground sm:px-5"
                >
                    <span
                        aria-live="polite"
                        aria-atomic="true"
                        class="tabular-nums"
                    >
                        {offset + 1}–{Math.min(rows.length, offset + size)} of {rows.length}
                        {excluded ? "excluded" : "ready"}
                    </span>
                    <div class="flex items-center gap-1">
                        <Button
                            size="icon-sm"
                            variant="ghost"
                            aria-label="Previous sample rows"
                            disabled={offset === 0}
                            onclick={() => (offset -= size)}
                        >
                            <ChevronLeft />
                        </Button>
                        <Button
                            size="icon-sm"
                            variant="ghost"
                            aria-label="Next sample rows"
                            disabled={offset + size >= rows.length}
                            onclick={() => (offset += size)}
                        >
                            <ChevronRight />
                        </Button>
                    </div>
                </div>
            </div>
            <div
                class="flex flex-wrap items-center justify-between gap-4 border-t bg-muted/65 p-4 @min-[50rem]:flex-col @min-[50rem]:items-stretch @min-[50rem]:justify-center @min-[50rem]:border-t-0 @min-[50rem]:border-l @min-[50rem]:p-6"
            >
                <div class="min-w-0 flex-1 basis-44 @min-[50rem]:flex-none">
                    <p class="text-sm font-medium">Data check</p>
                    <p
                        class="mt-2 flex items-baseline gap-1.5 text-sm text-muted-foreground"
                    >
                        <span
                            class="text-[2rem] leading-tight font-medium tracking-[-.04em] text-foreground tabular-nums"
                        >
                            {review.rows.length}
                        </span>
                        of {file.inputs.length} rows ready
                    </p>
                    <div
                        class="mt-3 hidden h-7 items-stretch gap-px @min-[50rem]:flex"
                        aria-hidden="true"
                    >
                        {#each file.inputs as input (input.row)}
                            {@const skipped = skippedRows.has(input.row)}
                            <span
                                class={[
                                    "flex-1 rounded-sm transition-colors",
                                    skipped
                                        ? excluded
                                            ? "bg-amber-600"
                                            : "bg-amber-600/50"
                                        : excluded
                                          ? "bg-primary/20"
                                          : "bg-primary/80",
                                ]}
                            ></span>
                        {/each}
                    </div>
                    <button
                        class="mt-3 inline-flex cursor-pointer items-center gap-1 text-left text-sm text-muted-foreground hover:text-primary"
                        type="button"
                        onclick={() => show(!excluded)}
                    >
                        {excluded
                            ? "Show ready rows"
                            : "Why " + review.skipped.length + " were excluded"}
                        <ChevronRight class="size-3.5" />
                    </button>
                </div>
                <ActionButton
                    data-quick="orders"
                    aria-label={"Review messy orders · Orders.csv · " +
                        file.inputs.length +
                        " rows"}
                    class="h-10 rounded-full bg-foreground px-4 text-background hover:bg-foreground/85 @min-[50rem]:mt-2"
                    action={open}
                >
                    <span class="@max-[50rem]:hidden">Review messy orders</span>
                    <span class="@min-[50rem]:hidden">Review</span>
                    <ArrowRight data-icon="inline-end" />
                </ActionButton>
            </div>
        </div>
    </div>
{/if}
