<!--
    @component
    Up to 5 records and 8 columns of a verified source preview, as text.
-->
<script lang="ts">
    import * as Table from "#lib/components/ui/table/index.js";
    import type { SnapshotPreview } from "./types.ts";

    let { preview }: { preview: SnapshotPreview } = $props();

    const fields = $derived(preview.fields.slice(0, 8));
</script>

<div class="flex flex-col gap-2">
    <Table.Root>
        <Table.Header>
            <Table.Row>
                {#each fields as field (field.path)}
                    <Table.Head>{field.path}</Table.Head>
                {/each}
            </Table.Row>
        </Table.Header>
        <Table.Body>
            {#each preview.sample.slice(0, 5) as row, index (index)}
                <Table.Row>
                    {#each fields as field (field.path)}
                        <Table.Cell class="max-w-48 truncate">
                            {row[field.path] ?? ""}
                        </Table.Cell>
                    {/each}
                </Table.Row>
            {/each}
        </Table.Body>
    </Table.Root>
    <p class="text-xs text-muted-foreground">
        Up to 5 records, 8 columns and 500 characters per cell shown. Full files
        remain available for download.
    </p>
</div>
