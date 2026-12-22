<script lang="ts">
    import { resolve } from "$app/paths";
    import { useStudio } from "#lib/state/context.ts";
    import { capacityNotice, managedMoney } from "./managed.ts";
    import type { CapacityBlock } from "./types.ts";

    let { first, checks }: { first: CapacityBlock; checks?: CapacityBlock[] } =
        $props();
    const studio = useStudio();
    // A new tab must authenticate independently. A token only exists in this tab.
    const admin = $derived(studio.workspace?.workspace_role === "admin");
    const canOpen = $derived(
        admin && studio.session && !studio.token && studio.connected,
    );
    const names = {
        requests: "Inference",
        workspace: "Monthly workspace budget",
        project: "Monthly project budget",
        compute: "Compute",
    };
    const reviewCompute = $derived(
        (checks?.length ? checks : [first]).some(
            (item) => item.reason === "compute",
        ),
    );
    const gaps = $derived(
        (checks?.length ? checks : [first]).filter(
            (item) =>
                item.reason !== "active_runs" && item.reason !== "model_files",
        ).length,
    );
</script>

{#if !checks?.length}
    <p class="text-sm" role="status">{capacityNotice(first, admin)}</p>
{:else}
    <div
        class="min-w-0 rounded-md border bg-muted/30 p-3 text-sm break-words"
        role="status"
    >
        <p class="font-medium">Run blocked. Nothing reserved.</p>
        <ul class="mt-2 space-y-2">
            {#each checks as check (check.reason)}
                <li>
                    {#if check.reason === "active_runs" || check.reason === "model_files"}
                        {capacityNotice(check)}
                    {:else}
                        <div
                            class="flex flex-wrap justify-between gap-x-3 font-medium"
                        >
                            <span>{names[check.reason]}</span>
                            <span class="tabular-nums">
                                {managedMoney(check.shortfall_usd)} short
                            </span>
                        </div>
                        <p class="text-xs text-muted-foreground">
                            {managedMoney(check.required_usd)} needed · {managedMoney(
                                check.available_usd,
                            )} left{#if Number(check.over_limit_usd) > 0}
                                · {managedMoney(check.over_limit_usd)} already over
                                the limit{/if}
                        </p>
                    {/if}
                </li>
            {/each}
        </ul>
        {#if gaps}
            <p class="mt-2 border-t pt-2 text-xs leading-relaxed">
                {#if gaps > 1}These limits overlap. Don’t add the gaps together.{/if}
                {#if checks.some((item) => item.reason === "workspace" || item.reason === "project")}
                    {#if admin}
                        You can edit monthly limits in Budgets.
                    {:else}
                        Ask a workspace admin to review Budgets.
                    {/if}
                {/if}
                {#if checks.some((item) => item.reason === "requests")}
                    Reduce serving requests or ask the operator to review the
                    inference limit.
                {/if}
                {#if reviewCompute}
                    {#if canOpen}
                        Review compute holds before requesting a higher limit.
                    {:else}
                        Ask the operator to review compute holds and the compute
                        limit.
                    {/if}
                {/if}
            </p>
        {/if}
    </div>
{/if}
{#if gaps && canOpen}
    <p class="mt-2 text-xs leading-relaxed text-muted-foreground">
        <a
            class="font-medium text-primary underline underline-offset-2"
            href={resolve(
                `/(app)/budgets?workspace=${encodeURIComponent(studio.workspaceId)}${reviewCompute ? "&review=compute" : ""}`,
            )}
            target="_blank"
            rel="noopener noreferrer"
        >
            {reviewCompute
                ? "Review compute holds in a new tab"
                : "Open Budgets in a new tab"}
        </a>
        <span aria-hidden="true">↗</span>
        Return here to check the run again.
    </p>
{/if}
