<!--
    @component
    Up to 5 records and 8 columns of a verified source preview, as text.
-->
<script lang="ts">
    import { SvelteMap } from "svelte/reactivity";
    import * as Table from "#lib/components/ui/table/index.js";
    import type { SnapshotPreview } from "./types.ts";

    let { preview }: { preview: SnapshotPreview } = $props();

    let reveal = $state(false);
    const sample = $derived(preview.sample.slice(0, 5));
    const fields = $derived(preview.fields.slice(0, 8));
    // Group hashes and UUIDs distinguish records, but drown out the actual questions.
    // Use a preview-local ordinal for identical values, leaving the source untouched.
    const identifiers = $derived.by(() => {
        const byColumn = new SvelteMap<string, Map<string, number>>();
        for (const { path } of fields) {
            const values = sample.map((row) => row[path]).filter(Boolean);
            if (
                values.length &&
                values.every((value) =>
                    /^(?:[a-f\d]{32,64}|[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})$/i.test(
                        value,
                    ),
                )
            ) {
                byColumn.set(
                    path,
                    new Map(
                        Array.from(new Set(values), (value, i) => [
                            value,
                            i + 1,
                        ]),
                    ),
                );
            }
        }
        return byColumn;
    });
    const rank = (path: string) =>
        identifiers.has(path)
            ? 2
            : /^(prompt|input|question)$/i.test(path)
              ? 0
              : 1;
    const ordered = $derived(
        [...fields].sort((a, b) => rank(a.path) - rank(b.path)),
    );
</script>

<div class="flex flex-col gap-2">
    <Table.Root>
        <Table.Header>
            <Table.Row>
                {#each ordered as field (field.path)}
                    <Table.Head>{field.path}</Table.Head>
                {/each}
            </Table.Row>
        </Table.Header>
        <Table.Body>
            {#each sample as row, index (index)}
                <Table.Row>
                    {#each ordered as field (field.path)}
                        {@const value = row[field.path] ?? ""}
                        {@const ordinal = identifiers
                            .get(field.path)
                            ?.get(value)}
                        <Table.Cell
                            class="max-w-xs align-top wrap-anywhere whitespace-normal"
                        >
                            {#if ordinal && !reveal}
                                <span
                                    class="text-xs text-muted-foreground tabular-nums"
                                >
                                    #{ordinal}
                                </span>
                            {:else if ordinal}
                                <code class="text-xs break-all select-all">
                                    {value}
                                </code>
                            {:else if value.length > 120}
                                <details>
                                    <summary class="cursor-pointer">
                                        {value.slice(0, 96)}…
                                    </summary>
                                    <p class="pt-1 whitespace-pre-wrap">
                                        {value}
                                    </p>
                                </details>
                            {:else}
                                {value}
                            {/if}
                        </Table.Cell>
                    {/each}
                </Table.Row>
            {/each}
        </Table.Body>
    </Table.Root>
    <div
        class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground"
    >
        <span>
            Preview · {sample.length} of {preview.record_count ??
                preview.sample.length} rows · up to 500 characters per cell
        </span>
        {#if identifiers.size}
            <button
                type="button"
                class="cursor-pointer text-primary hover:underline"
                aria-pressed={reveal}
                onclick={() => (reveal = !reveal)}
            >
                {reveal ? "Hide original IDs" : "Show original IDs"}
            </button>
        {/if}
    </div>
</div>
