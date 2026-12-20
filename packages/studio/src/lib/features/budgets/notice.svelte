<script lang="ts">
    import { resolve } from "$app/paths";
    import { ApiError } from "#lib/api/errors.ts";
    import { budgetMoney } from "#lib/format/index.ts";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { watchBudget } from "./watch.ts";
    import type { Workspace } from "#lib/features/data/types.ts";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();
    const workspace = $derived(studio.workspace);
    const visible = $derived(
        studio.connected &&
            workspace?.workspace_role === "admin" &&
            studio.page !== "budgets",
    );
    const alert = $derived(workspace?.budget_alert);
    let denied = $state.raw<Workspace>();

    $effect(() => {
        const current = workspace;
        // A signed-in admin on Billing already gets the entire balance including
        // project alerts. Avoid a second timer racing a newer balance after save.
        const fullBalance =
            studio.page === "billing" &&
            studio.session?.method === "cloudflare_access" &&
            !studio.token;
        if (!visible || fullBalance || !current || current === denied) return;
        const epoch = studio.epoch;
        const id = studio.workspaceId;
        return watchBudget(studio, "budget.notice", async (tick) => {
            const active = () =>
                tick.active &&
                visible &&
                studio.epoch === epoch &&
                studio.workspaceId === id &&
                workspace === current;
            if (!active()) return;
            try {
                const result = await studio.api<{
                    alert: Workspace["budget_alert"] | null;
                }>("/v1/workspace-budget/notice", { signal: tick.signal });
                if (!active()) return;
                if (!result || result.alert === undefined) throw new Error();
                current.budget_alert = result.alert ?? undefined;
                current.budget_notice_unavailable = false;
            } catch (error) {
                if (!active()) return;
                if (error instanceof ApiError && error.status === 403) {
                    current.budget_alert = undefined;
                    denied = current;
                }
                current.budget_notice_unavailable = true;
            }
        });
    });
</script>

{#if visible && (alert || workspace?.budget_notice_unavailable)}
    <Alert.Root class="mb-4">
        <TriangleAlertIcon />
        <Alert.Title
            class="flex min-w-0 flex-wrap items-center justify-between gap-2"
        >
            <span class="min-w-0 [overflow-wrap:anywhere]">
                {#if workspace?.budget_notice_unavailable}
                    Budget updates unavailable. Check the balance before
                    starting paid work.
                {:else if alert}
                    {alert.project ?? "Workspace"} · {alert.status ===
                    "exhausted"
                        ? "Monthly limit reached"
                        : budgetMoney(alert.available_usd) + " left this month"}
                    {#if alert.other_alerts}
                        · {alert.other_alerts} more {alert.other_alerts === 1
                            ? "alert"
                            : "alerts"}
                    {/if}
                {/if}
            </span>
            <a class="text-primary underline" href={resolve("/(app)/budgets")}>
                Review budget
            </a>
        </Alert.Title>
    </Alert.Root>
{/if}
