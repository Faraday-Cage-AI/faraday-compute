<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceApplication } from "./access.ts";
    import type { ApplicationAccess } from "./releases.ts";

    const {
        access,
        blocked,
        busy,
    }: {
        access: ApplicationAccess;
        blocked: boolean;
        busy: boolean;
    } = $props();
    const studio = useStudio();
    const descriptions = {
        candidate: "Missing candidate access",
        baseline: "Missing baseline access",
        both: "Missing access to both models",
        unverified: "Couldn’t verify this grant",
    };
</script>

{#if access.issues.length}
    <section
        aria-label="Application access"
        class="flex min-w-0 flex-col gap-2 rounded-md border bg-muted/40 p-3"
    >
        <div role="status">
            <strong>
                {blocked
                    ? "Fix access before moving traffic"
                    : "Check access before rollback"}
            </strong>
            <p class="mt-1 text-xs">
                {#if blocked}
                    Review these grants, then refresh the release. Shadow checks
                    and rollback remain separate.
                {:else}
                    Restoring the baseline could interrupt these callers.
                {/if}
            </p>
        </div>
        <ul class="flex max-h-52 flex-col gap-2 overflow-y-auto">
            {#each access.issues as issue (issue.id)}
                <li
                    class="flex flex-wrap items-center justify-between gap-2 border-t pt-2"
                >
                    <div class="min-w-0">
                        <p class="font-medium break-all">
                            {issue.name ?? "Unverified grant"}
                        </p>
                        <p class="text-xs text-muted-foreground">
                            {descriptions[issue.missing]} · {issue.id.slice(
                                0,
                                8,
                            )}
                        </p>
                    </div>
                    <Button
                        size="sm"
                        variant="outline"
                        disabled={busy}
                        aria-label={"Review access for " +
                            (issue.name ?? issue.id)}
                        onclick={() =>
                            openInferenceApplication(studio, {
                                id: issue.id,
                                name: issue.name ?? undefined,
                            })}
                    >
                        Review access
                    </Button>
                </li>
            {/each}
        </ul>
    </section>
{:else if access.checked}
    <p class="text-xs text-muted-foreground">
        {access.checked === 1
            ? "1 grant covers both models for a previous caller."
            : `${access.checked} grants cover both models for previous callers.`}
    </p>
{:else}
    <p class="text-xs text-muted-foreground">
        No prior app grants to check. Confirm access to both models before
        routing traffic.
    </p>
{/if}
