<script lang="ts">
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { editableBudget, type Difference } from "./confirmation.ts";
    import type { Policy, Summary } from "./budget.ts";

    let {
        saved,
        changes,
        review,
        close,
    }: {
        saved: Summary;
        changes: Difference[];
        review: (draft: Policy) => void;
        close: () => void;
    } = $props();
    let selected = $state<string[]>([]);
    const draft = $derived.by(() => {
        const next = editableBudget(saved);
        for (const row of changes) {
            if (selected.includes(row.name)) row.apply(next);
        }
        return next;
    });
</script>

<Dialog.Content
    class="max-h-[90dvh] scroll-pb-28 overflow-y-auto pb-0 sm:max-w-lg"
>
    <Dialog.Header>
        <Dialog.Title>Budget changed</Dialog.Title>
        <Dialog.Description>
            Select values from your draft to review. Unchecked limits keep their
            saved values.
        </Dialog.Description>
    </Dialog.Header>
    <table
        aria-label="Budget differences"
        class="w-full table-fixed text-left text-sm [overflow-wrap:anywhere] tabular-nums"
    >
        <thead class="sticky top-0 bg-popover text-xs text-muted-foreground">
            <tr class="max-[380px]:grid max-[380px]:grid-cols-2">
                <th class="pb-2 font-medium max-[380px]:sr-only">Setting</th>
                <th class="pb-2 font-medium">Saved</th>
                <th class="pb-2 font-medium">Your draft</th>
            </tr>
        </thead>
        <tbody>
            {#each changes as row (row.name)}
                <tr
                    class="border-t max-[380px]:grid max-[380px]:grid-cols-2 max-[380px]:items-center"
                >
                    <th
                        scope="row"
                        class="py-3 pr-2 font-medium max-[380px]:col-span-2 max-[380px]:pb-0"
                    >
                        {row.name}
                    </th>
                    <td class="pr-2">{row.saved}</td>
                    <td>
                        <label
                            class="flex cursor-pointer flex-wrap items-center gap-x-2 py-3"
                        >
                            <input
                                type="checkbox"
                                class="size-4 shrink-0 accent-primary"
                                aria-label={"Use draft for " +
                                    row.name +
                                    " · " +
                                    row.draft}
                                bind:group={selected}
                                value={row.name}
                            />
                            <span class="min-w-0">{row.draft}</span>
                        </label>
                    </td>
                </tr>
            {/each}
        </tbody>
    </table>
    {#if draft.projects.length > 32}
        <p role="alert" class="text-sm text-destructive">
            Choose at most 32 project limits.
        </p>
    {/if}
    <Dialog.Footer class="sticky bottom-0 bg-popover pt-2 pb-4">
        <Button type="button" variant="outline" onclick={close}>
            View saved budget
        </Button>
        <Button
            type="button"
            disabled={!selected.length || draft.projects.length > 32}
            onclick={() => review(draft)}
        >
            Review edits
        </Button>
    </Dialog.Footer>
</Dialog.Content>
