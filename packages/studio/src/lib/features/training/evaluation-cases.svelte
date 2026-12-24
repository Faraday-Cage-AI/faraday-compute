<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import type { EvaluationCase } from "./types.ts";

    let { cases, id }: { cases: EvaluationCase[]; id: string } = $props();
    const studio = useStudio();
    let issuesOnly = $state(false);
    const issues = $derived(cases.filter((item) => item.result !== "correct"));
    const results = {
        correct: "Correct",
        incorrect: "Incorrect",
        error: "Error",
    };
    function download() {
        const lines = [
            "test_row,result,batch,batch_latency_ms,estimated_call_usd",
            ...cases.map((item) =>
                [
                    item.row,
                    item.result,
                    item.batch,
                    item.latency_ms,
                    item.estimated_call_usd ?? "",
                ].join(","),
            ),
        ];
        studio.saveBlob(
            new Blob([lines.join("\r\n") + "\r\n"], {
                type: "text/csv;charset=utf-8",
            }),
            "evaluation-" + id.slice(0, 12) + ".csv",
        );
    }
</script>

<details class="min-w-0 rounded-md border text-sm">
    <summary class="cursor-pointer px-3 py-2.5 font-medium">
        Review test cases ({cases.length})
    </summary>
    <div
        class="flex flex-wrap items-center justify-between gap-2 border-t px-3 py-2"
    >
        {#if issues.length}
            <label class="flex cursor-pointer items-center gap-2">
                <input type="checkbox" bind:checked={issuesOnly} />
                Only misses and errors ({issues.length})
            </label>
        {:else}
            <span>All correct</span>
        {/if}
        <Button type="button" variant="outline" size="sm" onclick={download}>
            Download all as CSV
        </Button>
    </div>
    <div class="max-h-72 overflow-auto border-y">
        <table
            class="w-full text-right text-xs whitespace-nowrap tabular-nums"
            aria-label="Synthetic test cases"
        >
            <thead class="sticky top-0 bg-muted">
                <tr class="*:px-2 *:py-2 *:font-medium">
                    <th scope="col">Row</th>
                    <th scope="col" class="text-left">Result</th>
                    <th scope="col">Batch</th>
                    <th scope="col">Time (ms)</th>
                    <th scope="col">Est. USD</th>
                </tr>
            </thead>
            <tbody class="divide-y">
                {#each issuesOnly && issues.length ? issues : cases as item (item.row)}
                    <tr class="*:px-2 *:py-2">
                        <th scope="row" class="font-medium">{item.row}</th>
                        <td
                            class="text-left"
                            class:text-destructive={item.result !== "correct"}
                        >
                            {results[item.result]}
                        </td>
                        <td>{item.batch}</td>
                        <td>{item.latency_ms}</td>
                        <td>
                            {item.estimated_call_usd
                                ?.replace(/0+$/, "")
                                .replace(/\.$/, "") ?? "Unpriced"}
                        </td>
                    </tr>
                {/each}
            </tbody>
        </table>
    </div>
    <p class="p-3 text-xs text-muted-foreground">
        Rows follow the original synthetic test split. Each row shows the full
        batch time and an equal share of its estimated GPU cost. Startup and
        idle time are excluded.
    </p>
</details>
