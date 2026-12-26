<script lang="ts">
    import { resolve } from "$app/paths";
    import { budgetMoney } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { sameOwner, supportsSavedServing } from "./customer-compute.ts";
    import { onDestroy } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import {
        computeAmount,
        managedMicros,
        managedMoney,
        refreshBudgetCatalog,
    } from "./managed.ts";
    import { monthlyBlocks, pinnedMinimum } from "./stage-budget.ts";
    import type { ManagedCatalog } from "./types.ts";

    let {
        catalog,
        inProfile = false,
    }: { catalog: ManagedCatalog | null; inProfile?: boolean } = $props();
    const studio = useStudio();
    const controller = new AbortController();
    onDestroy(() => controller.abort());
    const pin = $derived(pinnedMinimum(catalog));
    const minimum = $derived(
        pin?.minimum_text_compute_usd ?? catalog?.minimum_text_compute_usd,
    );
    const available = $derived(catalog?.compute_allowance?.available_usd);
    const verified = $derived(computeAmount(available));
    const gap = $derived(
        computeAmount(minimum) && computeAmount(available)
            ? managedMicros(minimum) - managedMicros(available)
            : 0n,
    );
    const account = $derived(catalog?.customer_compute);
    const current = $derived(
        !studio.managed.error &&
            studio.connected &&
            sameOwner(catalog) &&
            (!account ||
                (account.workspace === studio.workspaceId &&
                    /^[a-f0-9]{64}$/.test(
                        catalog?.compute?.profile_sha256 ?? "",
                    ))) &&
            (supportsSavedServing(catalog) ||
                (account &&
                    catalog?.customer_setup_only &&
                    catalog.available === false &&
                    catalog.compute?.serve_saved === true)),
    );
    const blocks = $derived(monthlyBlocks(pin ?? catalog));
    const pinNeeded = $derived(
        pin &&
            verified &&
            available &&
            catalog?.minimum_text_compute_usd &&
            (managedMicros(available) <
                managedMicros(catalog.minimum_text_compute_usd) ||
                !!monthlyBlocks(catalog)?.length),
    );
    const monthly = $derived(blocks === null || blocks.length > 0);
    const admin = $derived(studio.workspace?.workspace_role === "admin");
    const canOpen = $derived(admin && studio.session && !studio.token);
    const holds = $derived(catalog?.compute_holds);
    const reviewHolds = $derived(
        gap > 0n &&
            catalog?.execution === "aws-sagemaker" &&
            Number.isSafeInteger(holds?.finished?.run_count) &&
            (holds?.finished?.run_count ?? 0) > 0 &&
            computeAmount(holds?.finished?.total_usd) &&
            managedMicros(holds.finished.total_usd) > 0n,
    );
</script>

{#if current && catalog?.project && computeAmount(minimum)}
    {#if !verified || gap > 0n || monthly || pinNeeded}
        <aside
            aria-label="Training budget"
            class="my-3 flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-lg border bg-muted/30 px-4 py-3 text-sm [overflow-wrap:anywhere]"
        >
            <div class="min-w-0 space-y-1 tabular-nums">
                {#if pin}
                    <p class="text-xs">
                        Lowest hold with {pin.instance_type} only · {managedMoney(
                            minimum,
                        )} for 60 seconds per stage. No GPU fallback.
                    </p>
                {/if}
                {#if !verified}
                    <p class="font-medium">Compute allowance unverified</p>
                    <p class="text-xs">
                        Recheck the balance before training. The minimum hold is {managedMoney(
                            minimum,
                        )}.
                    </p>
                {:else if gap > 0n}
                    <details>
                        <summary class="cursor-pointer font-medium">
                            Compute allowance short by {budgetMoney(
                                Number(gap) / 1_000_000,
                            )}
                        </summary>
                        <p class="mt-1 text-xs">
                            Minimum training and evaluation hold {managedMoney(
                                minimum,
                            )}
                            · {managedMoney(available)} available
                        </p>
                    </details>
                    <p class="text-xs">
                        {#if reviewHolds}
                            {canOpen
                                ? "Review holds from finished runs on this profile."
                                : "Ask an admin to review this profile’s finished runs."}
                        {:else if computeAmount(holds?.active_usd) && managedMicros(holds.active_usd) > 0n}
                            Active runs have funds on hold. Recheck when they
                            finish.
                        {:else}
                            Ask the operator to review this compute profile.
                            Changing the monthly budget won’t increase its
                            allowance.
                        {/if}
                    </p>
                {/if}
                {#if blocks === null}
                    <p class="font-medium">Monthly budget check unavailable</p>
                    <p class="text-xs">
                        Ask the operator to check the workspace ledger before
                        training.
                    </p>
                {:else}
                    {#each blocks as block (block.reason)}
                        <details>
                            <summary class="cursor-pointer font-medium">
                                {block.reason === "workspace"
                                    ? "Monthly workspace budget"
                                    : `Monthly project budget · ${catalog.project}`}
                                · {managedMoney(block.shortfall_usd)} short
                            </summary>
                            <p class="mt-1 text-xs">
                                {managedMoney(block.required_usd)} needed · {managedMoney(
                                    block.available_usd,
                                )} available
                                {#if managedMicros(block.required_usd) > managedMicros(minimum)}
                                    · Includes checkpoint storage
                                {/if}
                                {#if managedMicros(block.over_limit_usd) > 0n}
                                    · {managedMoney(block.over_limit_usd)} already
                                    over the limit
                                {/if}
                            </p>
                        </details>
                    {/each}
                    {#if blocks.length + Number(gap > 0n) > 1}
                        <p class="text-xs">
                            These limits overlap. Don’t add the gaps together.
                        </p>
                    {/if}
                    {#if blocks.length && !canOpen}
                        <p class="text-xs">
                            {admin
                                ? "Review monthly limits in Budgets."
                                : "Ask a workspace admin to review Budgets."}
                        </p>
                    {/if}
                {/if}
                {#if !verified || gap > 0n || monthly}
                    <p class="text-xs text-muted-foreground">
                        You can still prepare data and build evaluations.
                    </p>
                {/if}
            </div>
            <div class="flex flex-wrap items-center gap-3">
                {#if canOpen && (reviewHolds || monthly)}
                    <a
                        class="shrink-0 font-medium text-primary underline-offset-4 hover:underline"
                        href={resolve(
                            `/(app)/budgets?workspace=${encodeURIComponent(studio.workspaceId)}${reviewHolds ? "&review=compute" : ""}`,
                        )}
                        aria-label={reviewHolds
                            ? "Review holds in a new tab"
                            : "Open Budgets in a new tab"}
                        target="_blank"
                        rel="noopener noreferrer"
                    >
                        {reviewHolds ? "Review holds" : "Open Budgets"}
                        <span aria-hidden="true">↗</span>
                    </a>
                {/if}
                {#if !inProfile && catalog.compute?.profile_sha256}
                    <ActionButton
                        variant="outline"
                        size="sm"
                        action={() =>
                            refreshBudgetCatalog(
                                studio,
                                controller.signal,
                                "upload",
                            )}
                    >
                        Recheck budget
                    </ActionButton>
                {/if}
            </div>
        </aside>
    {:else if inProfile}
        <p class="text-xs text-muted-foreground tabular-nums">
            Minimum compute hold for training and evaluation {managedMoney(
                minimum,
            )} · {managedMoney(available)} available. Storage and inference are separate.
        </p>
    {/if}
{/if}
