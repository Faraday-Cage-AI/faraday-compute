<!-- A request budget and its compute sessions have independent lifecycles. -->
<script lang="ts">
    import { onMount } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import {
        displayAccount,
        validPlacement,
        type CustomerCompute,
    } from "#lib/features/training/customer-compute.ts";
    import { managedStatusLabel } from "#lib/features/training/managed.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { budgetMoney, timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";

    interface Session {
        run_id: string;
        name: string;
        model: string;
        phase: string;
        stop_requested: boolean;
        serving_hold_usd: string;
        customer_compute?: CustomerCompute;
        hourly_usd?: string;
        rate_basis?: "cluster" | "instance" | "ceiling";
        expires_at?: number;
        idle_expires_at?: number;
    }

    let {
        name,
        project,
        current,
    }: {
        name: string;
        project: string;
        current: () => boolean;
    } = $props();
    const studio = useStudio();
    let items = $state.raw<Session[] | null>(null);
    let loading = $state(false);

    function matches(run: Session) {
        const owner = run.customer_compute;
        return (
            /^[a-f0-9]{32}$/.test(run.run_id) &&
            (!owner ||
                (owner.workspace === studio.workspaceId &&
                    validPlacement(
                        owner,
                        owner.provider === "aws"
                            ? "aws-sagemaker"
                            : "kubernetes",
                    )))
        );
    }

    async function refresh() {
        if (loading || !current()) return;
        loading = true;
        items = null;
        try {
            const reply = await studio.api<{
                budget: string;
                project: string;
                items: Session[];
            }>(
                "/v1/managed-runs/budget-sessions?budget=" +
                    encodeURIComponent(name),
            );
            if (
                current() &&
                reply.budget === name &&
                reply.project === project &&
                Array.isArray(reply.items) &&
                reply.items.every(matches)
            )
                items = reply.items;
        } catch {
            // A failed compute read must leave pause and reconciliation available.
        } finally {
            loading = false;
        }
    }

    function status(run: Session) {
        if (run.phase === "attention") return "Needs attention";
        if (run.stop_requested || run.phase === "stopping") return "Stopping";
        if (run.phase === "serving") return "Session open";
        if (run.phase === "staging") return "Preparing";
        return managedStatusLabel({ phase: run.phase });
    }

    function deadline(run: Session) {
        if (run.phase !== "serving" || run.stop_requested) return "";
        const idle = run.idle_expires_at;
        if (idle && (!run.expires_at || idle < run.expires_at))
            return "Idle stop " + timestamp(idle * 1000);
        return run.expires_at
            ? "Time limit " + timestamp(run.expires_at * 1000)
            : "";
    }

    onMount(() => {
        void refresh();
    });
</script>

<section
    aria-label="Managed compute"
    class="grid gap-2 rounded-lg border p-3 text-sm"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="font-medium">Managed compute</h3>
        <Button
            variant="link"
            size="sm"
            class="h-auto px-0"
            disabled={loading}
            onclick={refresh}
        >
            {loading ? "Checking…" : "Refresh sessions"}
        </Button>
    </div>
    {#if !loading}
        {#if !items}
            <p role="status" class="text-muted-foreground">
                Couldn’t check sessions. Verify active runs in Training.
            </p>
        {:else if !items.length}
            <p class="text-muted-foreground">
                No active managed runs use this budget.
            </p>
        {:else}
            <p>
                Pausing requests keeps compute running. Charges can continue
                until cleanup finishes.
            </p>
            {#each items as run (run.run_id)}
                <div
                    class="flex min-w-0 flex-wrap items-center justify-between gap-2 border-t pt-2"
                >
                    <div
                        class="grid min-w-0 gap-1 text-xs text-muted-foreground"
                    >
                        <p class="font-medium wrap-anywhere text-foreground">
                            {run.name} · {run.model} · {status(run)}
                            <span
                                class="font-mono font-normal text-muted-foreground"
                            >
                                {run.run_id.slice(0, 8)}
                            </span>
                        </p>
                        {#if run.customer_compute}
                            <span>{displayAccount(run.customer_compute)}</span>
                        {/if}
                        <span>
                            {#if run.hourly_usd}
                                {run.rate_basis === "ceiling"
                                    ? "Up to "
                                    : ""}{budgetMoney(run.hourly_usd)}/h before
                                credits ·
                            {/if}
                            {budgetMoney(run.serving_hold_usd)} serving hold
                        </span>
                        {#if deadline(run)}<span>{deadline(run)}</span>{/if}
                    </div>
                    <Button
                        size="sm"
                        variant="outline"
                        onclick={() => {
                            if (current() && matches(run))
                                openManagedRun(
                                    studio,
                                    { id: run.run_id },
                                    "budget",
                                );
                        }}
                    >
                        View session
                    </Button>
                </div>
            {/each}
        {/if}
    {/if}
</section>
