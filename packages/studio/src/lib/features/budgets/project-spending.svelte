<script lang="ts">
    import Panel from "#lib/components/studio/panel.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { managedMicros } from "#lib/features/training/managed.ts";
    import { budgetMoney } from "#lib/format/index.ts";
    import { archiveSize } from "#lib/features/models/storage.ts";
    import { kinds, type ProjectUsage, type Summary } from "./budget.ts";

    let {
        summary,
        rows,
        edit,
        disabled,
    }: {
        summary: Summary;
        rows: ProjectUsage[];
        edit: (project?: string) => void;
        disabled: boolean;
    } = $props();

    const types = Object.keys(kinds) as (keyof typeof kinds)[];
    let filter = $state("");
    let shown = $state(8);
    const projects = $derived(
        rows.filter((p) => p.project.includes(filter.trim().toLowerCase())),
    );
    const caps = $derived(new Map(summary.projects.map((p) => [p.project, p])));
</script>

<Panel title="Project spending" count={rows.length}>
    {#if Number(summary.finished_compute_held_usd) > 0}
        <p class="mb-3 text-sm text-muted-foreground">
            Finished jobs still hold <strong class="text-foreground">
                {budgetMoney(summary.finished_compute_held_usd)}
            </strong>. These funds stay reserved until an operator confirms the
            provider charges.
        </p>
    {/if}
    {#if rows.length > 8 || filter}
        <Input
            type="search"
            aria-label="Find a project"
            placeholder="Find a project"
            bind:value={filter}
            oninput={() => (shown = 8)}
            maxlength={63}
        />
    {/if}
    <ul class="grid min-w-0 divide-y text-sm">
        {#each projects.slice(0, shown) as row (row.project)}
            {@const cap = caps.get(row.project)}
            <li
                class="grid min-w-0 gap-2 py-3 [overflow-wrap:anywhere] first:pt-1 last:pb-0"
            >
                <div
                    class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1"
                >
                    <strong class="min-w-0 font-medium">{row.project}</strong>
                    {#if cap}
                        <span class="tabular-nums">
                            {#if cap.status === "exhausted"}
                                {budgetMoney(cap.limit_usd)} limit reached
                            {:else if summary.available_usd && managedMicros(summary.available_usd) < managedMicros(cap.available_usd)}
                                {budgetMoney(summary.available_usd)} available · workspace
                                limit
                                <span
                                    class="block text-xs text-muted-foreground"
                                >
                                    {budgetMoney(cap.available_usd)} left of {budgetMoney(
                                        cap.limit_usd,
                                    )} project limit
                                </span>
                            {:else}
                                {budgetMoney(cap.available_usd)} left of {budgetMoney(
                                    cap.limit_usd,
                                )}
                                {#if cap.status === "near"}
                                    · At least 80% committed{/if}
                            {/if}
                        </span>
                    {:else if caps.size < 32}
                        <Button
                            variant="outline"
                            size="sm"
                            {disabled}
                            aria-label={"Set limit for " + row.project}
                            onclick={() => edit(row.project)}
                        >
                            Set limit
                        </Button>
                    {:else}
                        <span class="text-muted-foreground">
                            Workspace limit only
                        </span>
                    {/if}
                </div>
                {#if cap?.status === "exhausted"}
                    <p class="font-medium">
                        New paid work is blocked for this project.
                    </p>
                {/if}
                <details>
                    <summary
                        class="cursor-pointer text-muted-foreground tabular-nums hover:text-foreground"
                    >
                        {budgetMoney(row.recorded_usd)} recorded · {budgetMoney(
                            row.held_usd,
                        )} held
                        {#if summary.archive_usd_per_gib_month && row.archive_bytes}
                            · {budgetMoney(row.archive_reserve_usd)} for archives
                        {/if}
                    </summary>
                    <dl
                        class="mt-2 grid gap-2 rounded-lg bg-muted p-3 text-xs tabular-nums"
                    >
                        {#each types as k (k)}
                            {@const activity = row.usage[k]}
                            {#if activity}
                                <div
                                    class="flex flex-wrap justify-between gap-1"
                                >
                                    <dt>{kinds[k]}</dt>
                                    <dd>
                                        {budgetMoney(activity.recorded_usd)} recorded
                                        · {budgetMoney(activity.held_usd)} held
                                    </dd>
                                </div>
                            {/if}
                        {/each}
                        {#if row.archive_bytes}
                            <div class="flex flex-wrap justify-between gap-1">
                                <dt>Model archives and pending uploads</dt>
                                <dd>{archiveSize(row.archive_bytes)}</dd>
                            </div>
                        {/if}
                        {#if Number(row.active_compute_held_usd) > 0 || Number(row.finished_compute_held_usd) > 0}
                            <div
                                class="flex flex-wrap justify-between gap-1 border-t pt-2"
                            >
                                <dt>Of the compute holds</dt>
                                <dd>
                                    {budgetMoney(row.active_compute_held_usd)} active
                                    · {budgetMoney(
                                        row.finished_compute_held_usd,
                                    )} finished
                                </dd>
                            </div>
                        {/if}
                    </dl>
                </details>
            </li>
        {:else}
            <li class="py-2 text-muted-foreground">No matching projects.</li>
        {/each}
    </ul>
    {#if projects.length > shown}
        <Button variant="outline" size="sm" onclick={() => (shown += 8)}>
            Show more projects
        </Button>
    {/if}
</Panel>
