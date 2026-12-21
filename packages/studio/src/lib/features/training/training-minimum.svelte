<script lang="ts">
    import { resolve } from "$app/paths";
    import { useStudio } from "#lib/state/context.ts";
    import { supportsSavedServing } from "./customer-compute.ts";
    import { managedMicros, managedMoney } from "./managed.ts";
    import type { ManagedCatalog } from "./types.ts";

    let { catalog }: { catalog: ManagedCatalog | null } = $props();
    const studio = useStudio();
    const minimum = $derived(catalog?.minimum_text_compute_usd);
    const available = $derived(catalog?.compute_allowance?.available_usd);
    const money = (amount: unknown): amount is string =>
        typeof amount === "string" && /^\d{1,16}(?:\.\d{1,6})?$/.test(amount);
    const gap = $derived(
        money(minimum) && money(available)
            ? managedMicros(minimum) - managedMicros(available)
            : 0n,
    );
    const canReview = $derived(
        studio.workspace?.workspace_role === "admin" &&
            studio.session &&
            !studio.token &&
            !!catalog?.compute_holds?.finished?.run_count,
    );
</script>

{#if studio.connected && catalog?.available && supportsSavedServing(catalog) && catalog.project && gap > 0n}
    <aside
        aria-label="Training budget"
        class="my-4 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-lg border bg-muted/30 px-4 py-3 text-sm"
    >
        <div class="min-w-0">
            <details>
                <summary class="cursor-pointer font-medium tabular-nums">
                    {#if gap < 10000n}
                        Training budget short by less than $0.01
                    {:else}
                        Training budget short by ${(
                            Number(gap) / 1_000_000
                        ).toFixed(2)}
                    {/if}
                </summary>
                <p class="mt-1 text-xs tabular-nums">
                    Minimum training and evaluation hold {managedMoney(minimum)}
                    · {managedMoney(available)} available
                </p>
            </details>
            <p class="mt-0.5 text-xs text-muted-foreground">
                You can still prepare data and build evaluations.
            </p>
        </div>
        {#if canReview && catalog.execution === "aws-sagemaker"}
            <a
                class="shrink-0 font-medium text-primary underline-offset-4 hover:underline"
                href={resolve(
                    `/(app)/budgets?workspace=${encodeURIComponent(studio.workspaceId)}&review=compute`,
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
