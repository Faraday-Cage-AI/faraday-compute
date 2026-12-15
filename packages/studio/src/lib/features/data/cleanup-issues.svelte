<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { NativeSelect } from "#lib/components/ui/native-select/index.js";
    let {
        skipped,
        disabled,
        fix,
        restore,
    }: {
        skipped: { row: number; reason: string }[];
        disabled: boolean;
        fix: (n: number) => void;
        restore: (n: number) => void;
    } = $props();
    let reason = $state("");
    let limit = $state(8);
    const reasons = $derived([...new Set(skipped.map((s) => s.reason))]);
    const filter = $derived(reasons.includes(reason) ? reason : "");
    const rows = $derived(
        filter ? skipped.filter((s) => s.reason === filter) : skipped,
    );
</script>

<details class="mt-2 text-sm">
    <summary class="cursor-pointer font-medium">Why rows were excluded</summary>
    <NativeSelect
        class="my-2 max-w-full"
        size="sm"
        aria-label="Filter excluded rows"
        value={filter}
        onchange={(e) => {
            reason = e.currentTarget.value;
            limit = 8;
        }}
    >
        <option value="">All issues ({skipped.length})</option>
        {#each reasons as r (r)}
            <option value={r}>
                {r === "Duplicate question" ? "Duplicates" : r} ({skipped.filter(
                    (s) => s.reason === r,
                ).length})
            </option>
        {/each}
    </NativeSelect>
    <ul class="max-h-60 divide-y overflow-auto">
        {#each rows.slice(0, limit) as r (r.row)}
            <li class="flex min-h-9 items-center justify-between gap-2">
                <span>Row {r.row} · {r.reason}</span>
                {#if r.reason === "Excluded by you"}
                    <Button
                        size="sm"
                        variant="link"
                        aria-label={"Restore row " + r.row}
                        {disabled}
                        onclick={() => restore(r.row)}
                    >
                        Restore
                    </Button>
                {:else if !["Duplicate question", "Malformed record"].includes(r.reason)}
                    <Button
                        size="sm"
                        variant="link"
                        aria-label={"Fix row " + r.row}
                        {disabled}
                        onclick={() => fix(r.row)}
                    >
                        Fix
                    </Button>
                {/if}
            </li>
        {/each}
    </ul>
    {#if limit < rows.length}
        <Button size="sm" variant="link" onclick={() => (limit += 25)}>
            Show more excluded rows
        </Button>
    {/if}
</details>
