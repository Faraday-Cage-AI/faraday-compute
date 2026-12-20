<script lang="ts">
    import Columns3Icon from "@lucide/svelte/icons/columns-3";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import * as DropdownMenu from "#lib/components/ui/dropdown-menu/index.js";
    import {
        defaultModelColumns,
        modelColumnNames,
        type ModelColumn,
    } from "#lib/storage.ts";

    let {
        columns,
        change,
    }: { columns: ModelColumn[]; change: (columns: ModelColumn[]) => void } =
        $props();

    function toggle(name: ModelColumn, visible: boolean) {
        change(
            modelColumnNames.filter((key) =>
                key === name ? visible : columns.includes(key),
            ),
        );
    }
</script>

<DropdownMenu.Root>
    <DropdownMenu.Trigger
        aria-label="Choose model columns"
        title="Choose model columns"
        class={buttonVariants({ variant: "outline", size: "icon" })}
    >
        <Columns3Icon aria-hidden="true" />
    </DropdownMenu.Trigger>
    <DropdownMenu.Content align="end" class="w-48">
        <DropdownMenu.Label>Columns</DropdownMenu.Label>
        {#each modelColumnNames as name (name)}
            <DropdownMenu.CheckboxItem
                checked={columns.includes(name)}
                onCheckedChange={(value) => toggle(name, value)}
            >
                {name}
            </DropdownMenu.CheckboxItem>
        {/each}
        <DropdownMenu.Separator />
        <DropdownMenu.Item onSelect={() => change(defaultModelColumns)}>
            Reset columns
        </DropdownMenu.Item>
    </DropdownMenu.Content>
</DropdownMenu.Root>
