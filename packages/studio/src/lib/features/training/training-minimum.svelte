<script lang="ts">
    import { resolve } from "$app/paths";
    import { useStudio } from "#lib/state/context.ts";
    import { managedMicros, managedMoney } from "./managed.ts";
    import type { ManagedCatalog } from "./types.ts";

    let { catalog }: { catalog: ManagedCatalog | null } = $props();
    const studio = useStudio();
    const minimum = $derived(catalog?.minimum_text_compute_usd);
    const available = $derived(catalog?.compute_allowance?.available_usd);
    const money = (amount: unknown): amount is string =>
        typeof amount === "string" && /^\d{1,16}(?:\.\d{1,6})?$/.test(amount);
    const canReview = $derived(
        studio.workspace?.workspace_role === "admin" &&
            studio.session &&
            !studio.token &&
            !!catalog?.compute_holds?.finished?.run_count,
    );
</script>

{#if studio.connected && catalog?.available && catalog.execution === "aws-sagemaker" && catalog.project && money(minimum) && money(available) && managedMicros(available) < managedMicros(minimum)}
    <aside
        aria-label="Training budget"
        class="mt-4 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-lg border bg-muted/30 px-4 py-3 text-sm"
    >
        <div class="min-w-0">
            <p class="font-medium tabular-nums">
                Training and evaluation need a minimum hold of {managedMoney(
                    minimum,
                )}.
                {managedMoney(available)} available.
            </p>
            <p class="mt-0.5 text-xs text-muted-foreground">
                You can still prepare data and build evaluations.
            </p>
        </div>
        {#if canReview}
            <a
                class="shrink-0 font-medium text-primary underline-offset-4 hover:underline"
                href={resolve(
                    `/(app)/training?workspace=${encodeURIComponent(studio.workspaceId)}&review=holds`,
                )}
                aria-label="Review holds in a new tab"
                target="_blank"
                rel="noopener noreferrer"
            >
                Review holds
                <span aria-hidden="true">↗</span>
            </a>
        {/if}
    </aside>
{/if}
