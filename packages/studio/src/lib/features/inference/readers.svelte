<script lang="ts">
    import { readerName, type Run } from "./efficiency.ts";
    let {
        runs,
        count,
        select,
    }: { runs: Run[]; count: number; select: (id: string) => void } = $props();
    let speed = $state(false);
    let task = $state("");
    const eligible = $derived(
        runs.flatMap((run) => {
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
                [
                    "glossary",
                    "dictionary",
                    "phrases",
                    "roles",
                    "expanded_roles",
                ].includes(pass.field_kernel)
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
        }),
    );
    const tasks = $derived(
        Object.keys(eligible[0]?.reader.documents ?? {}).filter((name) => {
            const n = eligible[0].reader.documents[name].count;
            return (
                n > 0 &&
                eligible.every(
                    ({ reader }) => reader.documents[name]?.count === n,
                )
            );
        }),
    );
    const selectedTask = $derived(tasks.includes(task) ? task : "");
    const choices = $derived(
        eligible
            .map((item) => ({
                ...item,
                result: selectedTask
                    ? item.reader.documents[selectedTask]
                    : item.reader,
            }))
            .sort((a, b) =>
                speed
                    ? a.ms - b.ms || b.result.correct - a.result.correct
                    : b.result.correct - a.result.correct || a.ms - b.ms,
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
            <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
                {#if tasks.length > 1}
                    <select
                        aria-label="Compare reader accuracy by task"
                        class="h-8 rounded-md border bg-background px-2 text-sm"
                        value={selectedTask}
                        onchange={(event) => {
                            task = event.currentTarget.value;
                        }}
                    >
                        <option value="">All tasks</option>
                        {#each tasks as name (name)}
                            <option value={name}>
                                {name[0].toUpperCase() + name.slice(1)}
                            </option>
                        {/each}
                    </select>
                {/if}
                <p class="text-xs text-muted-foreground">
                    Time averages all {count.toLocaleString()} records in memory.
                </p>
            </div>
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
                            <th
                                class="hidden px-3 lg:table-cell"
                                title="Time to prepare the CPU reader after fitting the model"
                            >
                                Export
                            </th>
                            {#if !selectedTask}
                                <th
                                    class="hidden px-3 md:table-cell"
                                    title="Records with words outside the training set"
                                >
                                    New wording
                                </th>
                            {/if}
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
                        {#each choices as { run, reader, method, ms, result } (run.id)}
                            {@const fresh = selectedTask
                                ? undefined
                                : reader.wording?.new}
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
                                <td class="hidden px-3 lg:table-cell">
                                    {reader.fit_s.toFixed(2)} s
                                </td>
                                {#if !selectedTask}
                                    <td class="hidden px-3 md:table-cell">
                                        {fresh?.count
                                            ? fresh.correct + "/" + fresh.count
                                            : "—"}
                                    </td>
                                {/if}
                                <td class="px-1.5 md:px-3">
                                    {result.correct}/{result.count}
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
