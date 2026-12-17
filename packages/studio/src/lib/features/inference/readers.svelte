<script lang="ts">
    import { readerName, type Run } from "./efficiency.ts";
    let {
        runs,
        count,
        select,
    }: { runs: Run[]; count: number; select: (id: string) => void } = $props();
    let speed = $state(false);
    const choices = $derived(
        runs
            .flatMap((run) => {
                const reader = run.reader;
                const pass = run.rows.find((row) => row.mode === "operands");
                if (
                    !reader ||
                    !pass ||
                    run.source !== "local" ||
                    run.state !== "completed" ||
                    reader.count !== count ||
                    !count
                )
                    return [];
                const method =
                    pass.field_kernel &&
                    ["glossary", "dictionary", "phrases", "roles"].includes(
                        pass.field_kernel,
                    )
                        ? [
                              readerName(pass.field_kernel),
                              pass.bits + " bit",
                              pass.document_layers + "L",
                          ].join(" · ")
                        : "Independent CPU fit";
                return [
                    {
                        run,
                        reader,
                        method,
                        ms: (reader.seconds * 1000) / count,
                    },
                ];
            })
            .sort((a, b) =>
                speed
                    ? a.ms - b.ms || b.reader.correct - a.reader.correct
                    : b.reader.correct - a.reader.correct || a.ms - b.ms,
            ),
    );
</script>

{#if choices.length > 1}
    <details class="rounded-lg border bg-card">
        <summary class="cursor-pointer px-4 py-3 text-sm font-medium">
            Compare CPU readers
            <span class="ml-1 font-normal text-muted-foreground">
                {choices.length} runs
            </span>
        </summary>
        <div class="px-4 pb-4">
            <p class="mb-3 text-xs text-muted-foreground">
                Same {count.toLocaleString()} records. Time is the average per record
                in memory. New wording means a word was missing from training.
            </p>
            <div class="overflow-x-auto">
                <table
                    class="w-full text-right text-xs whitespace-nowrap tabular-nums"
                >
                    <caption class="sr-only">
                        Completed CPU readers on this study
                    </caption>
                    <thead class="text-muted-foreground">
                        <tr>
                            <th class="py-2 text-left">Source model</th>
                            <th class="hidden px-3 text-left md:table-cell">
                                Reader
                            </th>
                            <th class="hidden px-3 md:table-cell">
                                New wording
                            </th>
                            <th
                                class="px-1.5 md:px-3"
                                aria-sort={speed ? "none" : "descending"}
                            >
                                <button
                                    class="cursor-pointer underline-offset-4 hover:underline"
                                    onclick={() => (speed = false)}
                                >
                                    Correct {!speed ? "↓" : ""}
                                </button>
                            </th>
                            <th
                                class="pl-1 md:pl-3"
                                aria-sort={speed ? "ascending" : "none"}
                            >
                                <button
                                    class="cursor-pointer underline-offset-4 hover:underline"
                                    onclick={() => (speed = true)}
                                >
                                    Time {speed ? "↑" : ""}
                                </button>
                            </th>
                        </tr>
                    </thead>
                    <tbody>
                        {#each choices as { run, reader, method, ms } (run.id)}
                            {@const fresh = reader.wording?.new}
                            <tr class="border-t hover:bg-muted/40">
                                <th class="py-2 text-left font-medium">
                                    <button
                                        class="cursor-pointer text-primary underline-offset-4 hover:underline"
                                        aria-label={"Open " +
                                            run.model +
                                            " · " +
                                            method +
                                            " · " +
                                            new Date(
                                                run.started,
                                            ).toLocaleString()}
                                        onclick={() => select(run.id)}
                                    >
                                        {run.model}
                                    </button>
                                    <div
                                        class="mt-1 max-w-40 text-[11px] font-normal whitespace-normal text-muted-foreground md:hidden"
                                    >
                                        {method}
                                        {#if fresh?.count}
                                            <div>
                                                New wording {fresh.correct}/{fresh.count}
                                            </div>
                                        {/if}
                                    </div>
                                </th>
                                <td class="hidden px-3 text-left md:table-cell">
                                    {method}
                                </td>
                                <td class="hidden px-3 md:table-cell">
                                    {fresh?.count
                                        ? fresh.correct + "/" + fresh.count
                                        : "—"}
                                </td>
                                <td class="px-1.5 md:px-3">
                                    {reader.correct}/{reader.count}
                                </td>
                                <td class="pl-1 md:pl-3">{ms.toFixed(3)} ms</td>
                            </tr>
                        {/each}
                    </tbody>
                </table>
            </div>
        </div>
    </details>
{/if}
