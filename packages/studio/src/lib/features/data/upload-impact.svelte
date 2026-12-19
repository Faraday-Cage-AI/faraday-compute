<script lang="ts">
    import { onMount } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { useStudio } from "#lib/state/context.ts";

    interface UseReport {
        dataset_id: string;
        snapshot_id: string;
        checked_at: string;
        approved_by: string;
        withdrawal: { actor: string; withdrawn_at: string } | null;
        datasets: { id: string }[];
        environments: { id: string }[];
        managed_runs: {
            id: string;
            name: string;
            phase: string;
            requires_review: boolean;
            checkpoint_sha256: string | null;
            endpoint: string | null;
        }[];
        download_authorizations: { id: string }[];
        errors: string[];
    }

    let {
        dataset,
        snapshot,
        current,
    }: {
        dataset: string;
        snapshot: string;
        current: () => boolean;
    } = $props();
    const studio = useStudio();
    let report = $state<UseReport | null>(null);
    let failed = $state(false);
    let mounted = false;
    const review = $derived(
        report?.managed_runs.filter((run) => run.requires_review) ?? [],
    );
    const checkpoints = $derived(
        new Set(
            report?.managed_runs
                .map((run) => run.checkpoint_sha256)
                .filter(Boolean),
        ).size,
    );

    async function refresh() {
        if (!current()) return;
        report = null;
        failed = false;
        try {
            const result = await studio.api<UseReport>(
                "/v1/data/datasets/" + encodeURIComponent(dataset) + "/impact",
            );
            if (!mounted || !current()) return;
            if (
                result.dataset_id !== dataset ||
                result.snapshot_id !== snapshot
            ) {
                failed = true;
                return;
            }
            report = result;
        } catch {
            if (mounted && current()) failed = true;
        }
    }

    function download() {
        if (!report || !current()) return;
        studio.saveBlob(
            new Blob([JSON.stringify(report, null, 2)], {
                type: "application/json",
            }),
            "source-use-" + dataset.slice(0, 12) + ".json",
        );
    }

    onMount(() => {
        mounted = true;
        void refresh();
        return () => {
            mounted = false;
        };
    });
</script>

<section
    aria-label="Source use"
    class="grid min-w-0 gap-2 rounded-md border p-3 text-sm"
>
    {#if failed}
        <p role="alert">
            Couldn’t check which runs use this upload. Active runs may still be
            affected.
        </p>
    {:else if report}
        {#if report.errors.length}
            <p role="alert">Incomplete report. {report.errors.join(" ")}</p>
        {/if}
        <p class="font-medium">
            {#if report.withdrawal}
                Approval withdrawn by {report.withdrawal.actor} on {new Date(
                    report.withdrawal.withdrawn_at,
                ).toLocaleString()}
            {:else}
                Approved by {report.approved_by}
            {/if}
        </p>
        <p>
            {report.datasets.length}
            {report.datasets.length === 1 ? "dataset" : "datasets"} ·
            {report.environments.length}
            {report.environments.length === 1 ? "environment" : "environments"} ·
            {checkpoints}
            {checkpoints === 1 ? "checkpoint" : "checkpoints"}
        </p>
        {#if review.length}
            <p class="font-medium">Runs to review ({review.length})</p>
            <ul class="grid gap-1">
                {#each review as run (run.id)}
                    <li>
                        <button
                            class="cursor-pointer text-left break-all text-primary underline-offset-4 hover:underline"
                            onclick={() =>
                                openManagedRun(studio, { id: run.id })}
                        >
                            {run.name} · {run.phase}{run.endpoint
                                ? " · " + run.endpoint
                                : ""}
                        </button>
                    </li>
                {/each}
            </ul>
        {:else if !report.errors.length}
            <p>No active managed runs found.</p>
        {/if}
        <p class="text-xs text-muted-foreground">
            {report.download_authorizations.length} recorded download {report
                .download_authorizations.length === 1
                ? "authorization"
                : "authorizations"}. External copies need separate review.
            Checked {new Date(report.checked_at).toLocaleTimeString()}.
        </p>
    {:else}
        <p role="status">Checking datasets and managed runs…</p>
    {/if}
    {#if failed || report}
        <div class="flex flex-wrap gap-2">
            {#if report}
                <Button size="sm" variant="outline" onclick={download}>
                    Download report
                </Button>
            {/if}
            <Button size="sm" variant="ghost" onclick={refresh}>
                Check again
            </Button>
        </div>
    {/if}
</section>
