<script lang="ts">
    import { onMount, untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import SourcePermissionNote from "../environments/source-permission-note.svelte";
    import { sourceUseBlocked } from "../environments/source-permission.ts";
    import { benchmarkRestriction } from "./eval-check.ts";
    import { loadArtifact } from "./artifact.ts";
    import DatasetComparison from "./dataset-comparison.svelte";
    import DatasetHistory from "./dataset-history.svelte";
    import { openArtifact } from "./open.ts";
    import type { ArtifactManifest, DataArtifact } from "./types.ts";

    let {
        dataset,
        verifyDraft,
    }: {
        dataset: Pick<DataArtifact, "kind" | "id" | "name">;
        verifyDraft?: (version: ArtifactManifest) => Promise<boolean>;
    } = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = untrack(() => dataset.id);
    let manifest = $state.raw<ArtifactManifest>();
    let problem = $state("");
    let active = false;
    const here = $derived(
        studio.connected && studio.epoch === epoch && dataset.id === id,
    );

    // Recheck the exact saved revision and its permissions before any draft action.
    async function verify() {
        if (!active || !here) return false;
        try {
            const version = await loadArtifact(studio, {
                kind: "datasets",
                id,
            });
            if (!active || !here) return false;
            if (
                version.kind !== "datasets" ||
                version.id !== id ||
                typeof version.source_eligibility?.usable !== "boolean"
            )
                throw new Error("Unexpected dataset version");
            if (verifyDraft && !(await verifyDraft(version))) {
                if (active && here)
                    problem =
                        "This draft changed. Reopen it to check the latest revision.";
                return false;
            }
            if (!active || !here) return false;
            manifest = version;
            return (
                version.source_eligibility.usable &&
                !benchmarkRestriction(version)
            );
        } catch {
            if (active && here)
                problem =
                    "Couldn’t verify this version. Reopen it to try again.";
            return false;
        }
    }

    onMount(() => {
        active = true;
        void verify();
        return () => {
            active = false;
        };
    });
</script>

{#if here}
    {#if problem}
        <p role="alert" class="text-sm text-destructive">{problem}</p>
    {:else if !manifest}
        <p role="status" class="text-sm text-muted-foreground">
            Checking dataset…
        </p>
    {:else}
        {#if sourceUseBlocked(manifest.source_eligibility)}
            <SourcePermissionNote status={manifest.source_eligibility} />
        {:else}
            <DatasetHistory dataset={manifest.id} />
            {#if studio.workspace?.workspace_role !== "viewer"}
                {@const reason = benchmarkRestriction(manifest)}
                {#if reason}
                    <p class="mt-2 text-sm text-muted-foreground">{reason}</p>
                {:else}
                    <DatasetComparison
                        dataset={manifest.id}
                        verifyDraft={verifyDraft ? verify : undefined}
                    />
                {/if}
            {/if}
        {/if}
        <Button
            size="sm"
            variant="link"
            class="mt-2 px-0"
            onclick={() => openArtifact(studio, dataset)}
        >
            View dataset
        </Button>
    {/if}
{/if}
