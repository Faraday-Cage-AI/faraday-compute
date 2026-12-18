<script lang="ts">
    import type { Trial } from "./local-lora.ts";

    let {
        coverage,
        result,
        label_names,
    }: Pick<Trial, "coverage" | "result" | "label_names"> = $props();
    const labels = $derived(coverage ?? []);
    const absent = $derived(labels.filter((x) => !x.dev));
    const unknown = $derived(labels.filter((x) => !x.train));
    const counts = $derived(
        labels.map((x) => {
            const rows =
                result?.rows.filter((r) => r.expected === x.label) ?? [];
            return {
                ...x,
                name: label_names?.find((pair) => pair.label === x.label)?.name,
                base: rows.filter((r) => r.base === x.label).length,
                tuned: rows.filter((r) => r.tuned === x.label).length,
            };
        }),
    );
</script>

{#if labels.length}
    <details class="min-w-0 rounded-md border text-xs">
        <summary class="cursor-pointer px-3 py-2.5">
            <span class="font-medium">Label coverage</span>
            <span class="ml-1 text-muted-foreground">
                {labels.length - absent.length} of {labels.length} in development
            </span>
        </summary>
        <div class="max-h-60 overflow-auto">
            <table class="w-full text-right tabular-nums">
                <thead class="sticky top-0 bg-muted">
                    <tr class="[&>*]:px-2 [&>*]:py-2 [&>*]:font-medium">
                        <th class="text-left">Label</th>
                        <th>Train</th>
                        <th>Dev</th>
                        {#if result}<th>Base</th><th>LoRA</th>{/if}
                    </tr>
                </thead>
                <tbody>
                    {#each counts as row (row.label)}
                        <tr class="border-t [&>*]:px-2 [&>*]:py-2">
                            <th
                                class="text-left font-mono font-normal wrap-anywhere"
                            >
                                {row.label}
                                {#if row.name}<span
                                        class="font-sans text-muted-foreground"
                                    >
                                        · {row.name}
                                    </span>{/if}
                            </th>
                            <td>{row.train}</td>
                            <td>{row.dev}</td>
                            {#if result}
                                <td>
                                    {row.dev ? row.base + "/" + row.dev : "—"}
                                </td>
                                <td>
                                    {row.dev ? row.tuned + "/" + row.dev : "—"}
                                </td>
                            {/if}
                        </tr>
                    {/each}
                </tbody>
            </table>
        </div>
    </details>
    {#if absent.length || unknown.length}
        <p
            class="rounded-md bg-amber-50 px-3 py-2 text-sm wrap-anywhere text-amber-950 dark:bg-amber-950 dark:text-amber-100"
        >
            {#if absent.length}
                {#if absent.length === 1}No development examples for <strong>
                        {absent[0].label}
                    </strong>.{:else}{absent.length} labels have no development examples.{/if}
                Add independent examples before relying on this score.
            {/if}
            {#if unknown.length}
                {unknown.length === 1
                    ? "One label is"
                    : unknown.length + " labels are"} missing from training. Neither
                model can choose {unknown.length === 1 ? "it" : "them"}.
            {/if}
        </p>
    {/if}
{/if}
