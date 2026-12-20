<script lang="ts">
    import { resolve } from "$app/paths";
    import { budgetMoney } from "#lib/format/index.ts";
    import InfoIcon from "@lucide/svelte/icons/info";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import type { Workspace } from "#lib/features/data/types.ts";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();
    const workspace = $derived(studio.workspace);
    const failed = $derived(workspace?.errors.length ?? 0);
    let loading = $state.raw<Workspace>();
    let failedPage = $state.raw<Workspace>();

    async function loadMore(current: Workspace) {
        if (!current.inventory || !current.next_offset || loading === current)
            return;
        const epoch = studio.epoch;
        const active = () =>
            studio.connected &&
            studio.epoch === epoch &&
            studio.workspace === current;
        const query = new URLSearchParams({
            offset: String(current.next_offset),
            inventory: current.inventory,
        });
        loading = current;
        failedPage = undefined;
        try {
            const page = await studio.api<Workspace>(
                "/v1/data/workspace?" + query,
            );
            if (!active()) return;
            const rows = [
                ...(current.artifacts ?? []),
                ...(page.artifacts ?? []),
            ];
            const errors = [...current.errors, ...page.errors];
            const count = rows.length + errors.length;
            const identities = new Set(
                rows.map((row) => String(row.kind) + "/" + String(row.id)),
            );
            if (
                page.tenant !== current.tenant ||
                page.workspace_role !== current.workspace_role ||
                page.workspace_name !== current.workspace_name ||
                page.inventory !== current.inventory ||
                page.offset !== current.next_offset ||
                page.total !== current.total ||
                !page.total ||
                count > page.total ||
                count <= current.next_offset ||
                page.truncated !== count < page.total ||
                page.next_offset !== (page.truncated ? count : null) ||
                identities.size !== rows.length
            )
                throw new Error("Unexpected workspace page.");
            studio.workspace = {
                ...current,
                artifacts: rows,
                errors,
                truncated: page.truncated,
                next_offset: page.next_offset,
            };
        } catch {
            if (active()) failedPage = current;
        } finally {
            if (loading === current) loading = undefined;
        }
    }
</script>

{#if workspace?.budget_alert && workspace.workspace_role === "admin" && studio.page !== "budgets"}
    {@const alert = workspace.budget_alert}
    <Alert.Root class="mb-4">
        <TriangleAlertIcon />
        <Alert.Title class="flex flex-wrap items-center justify-between gap-2">
            <span>
                {alert.project ?? "Workspace"} · {alert.status === "exhausted"
                    ? "Monthly limit reached"
                    : budgetMoney(alert.available_usd) + " left this month"}
            </span>
            <a class="text-primary underline" href={resolve("/(app)/budgets")}>
                Review budget
            </a>
        </Alert.Title>
    </Alert.Root>
{/if}

{#if failed || workspace?.truncated}
    <div class="mb-4 flex flex-col gap-2">
        {#if failed}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Title>
                    {failed} artifacts failed integrity checks. Inspect the local
                    store before using them.
                </Alert.Title>
            </Alert.Root>
        {/if}
        {#if workspace?.truncated}
            <Alert.Root role="note">
                <InfoIcon />
                {#if workspace.inventory && workspace.next_offset && workspace.total}
                    <Alert.Title
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        {#if failedPage === workspace}
                            <span role="alert">
                                Couldn't load more data. Refresh the workspace
                                and try again.
                            </span>
                            <Button
                                size="sm"
                                variant="outline"
                                onclick={() => studio.refreshWorkspace()}
                            >
                                Refresh data
                            </Button>
                        {:else}
                            {workspace.next_offset} of {workspace.total} sources and
                            datasets checked
                            <Button
                                size="sm"
                                variant="outline"
                                disabled={loading === workspace}
                                onclick={() => workspace && loadMore(workspace)}
                            >
                                {loading === workspace
                                    ? "Loading…"
                                    : "Load more data"}
                            </Button>
                        {/if}
                    </Alert.Title>
                {:else}
                    <Alert.Title>
                        Showing the first 200 artifacts. Use the CLI to inspect
                        additional versions.
                    </Alert.Title>
                {/if}
            </Alert.Root>
        {/if}
    </div>
{/if}
