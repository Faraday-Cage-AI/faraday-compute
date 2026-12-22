<script lang="ts">
    import { resolve } from "$app/paths";
    import { untrack } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { budgetFields } from "#lib/features/inference/budgets/forms.ts";
    import { openInferenceBudget } from "#lib/features/inference/open.ts";
    import {
        budgetConfirmation,
        createAllowance,
    } from "#lib/features/inference/budgets/confirmation.svelte.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { displayAccount, sameOwner } from "./customer-compute.ts";
    import {
        refreshBudgetCatalog,
        refreshManagedRuns,
        trainingProfile,
    } from "./managed.ts";

    let {
        showReady = false,
        refreshKey = 0,
    }: { showReady?: boolean; refreshKey?: number } = $props();
    const studio = useStudio();
    let unavailable = $state(false);
    $effect(() => {
        const direct = studio.accountOnly;
        const retry = refreshKey;
        const epoch = studio.epoch;
        const workspace = studio.workspaceId;
        const role = studio.workspace?.workspace_role;
        unavailable = false;
        if (!showReady || !studio.connected || !role || (!direct && !retry))
            return;
        const controller = new AbortController();
        const read = untrack(() =>
            !direct && studio.managed.error
                ? refreshManagedRuns(studio)
                : refreshBudgetCatalog(studio, controller.signal),
        );
        void read.catch(() => {
            if (
                !controller.signal.aborted &&
                epoch === studio.epoch &&
                workspace === studio.workspaceId
            )
                unavailable = true;
        });
        return () => controller.abort();
    });
    const catalog = $derived(studio.managed.catalog);
    const budget = $derived(catalog?.customer_budget);
    const owner = $derived(catalog?.customer_compute);
    const allowance = $derived(catalog?.inference_allowance);
    const empty = $derived(
        budget?.status === "ready" && allowance?.remaining_requests === 0,
    );
    const viewer = $derived(studio.workspace?.workspace_role === "viewer");
    const valid = $derived(
        studio.connected &&
            studio.workspace &&
            !studio.managed.error &&
            owner?.workspace === studio.workspaceId &&
            sameOwner(catalog) &&
            !!catalog?.project &&
            !!budget?.name,
    );

    function create() {
        if (
            !valid ||
            !owner ||
            viewer ||
            !catalog?.project ||
            budget?.status !== "missing"
        )
            return;
        const pin = trainingProfile(catalog);
        if (!pin) return;
        const { name } = budget;
        const { project } = catalog;
        const epoch = studio.epoch;
        const fields = budgetFields().filter(
            (f) => f.name !== "name" && f.name !== "project",
        );
        for (const field of fields) {
            if (
                field.name === "max_usd" ||
                field.name === "reserve_per_request_usd"
            )
                field.value = "";
        }
        const sameProfile = () =>
            valid &&
            !viewer &&
            budget?.name === name &&
            catalog?.project === project &&
            trainingProfile(catalog) === pin;
        studio.openForm({
            title: "Set up inference budget",
            description: `${displayAccount(owner)} · ${project} · ${name}. This lifetime allowance covers requests. GPU time is separate. Saving starts no jobs.`,
            ...budgetConfirmation(
                studio,
                fields,
                "Create budget",
                (values) => {
                    if (budget?.status !== "missing")
                        throw new Error(
                            "The connection changed. Refresh and review the budget again.",
                        );
                    return createAllowance(studio, values, {
                        name,
                        project,
                        pin,
                    });
                },
                async (saved, result) => {
                    try {
                        await refreshBudgetCatalog(studio);
                    } catch {
                        if (epoch === studio.epoch && studio.connected)
                            throw new Error(
                                "Couldn’t refresh the allowance. Check status to verify it without resubmitting.",
                            );
                        return;
                    }
                    if (epoch !== studio.epoch || !studio.connected) return;
                    if (!sameProfile() || budget?.status === "missing") {
                        studio.notify(
                            "The connection changed. Review the current budget.",
                            true,
                        );
                        return;
                    }
                    if (
                        result === "different" ||
                        saved.config.project !== project ||
                        budget?.status === "wrong_project"
                    ) {
                        studio.notify(
                            "The saved budget has different settings. Review it before continuing.",
                            true,
                        );
                        if (
                            saved.config.project === project &&
                            budget?.status !== "wrong_project"
                        )
                            openInferenceBudget(studio, name);
                        return;
                    }
                    if (budget?.status === "unavailable") {
                        studio.notify(
                            "The budget needs review. Check active runs in Training.",
                            true,
                        );
                        return;
                    }
                    if (budget?.status === "paused")
                        studio.notify(
                            "The budget is paused. Review it before training.",
                            true,
                        );
                    else
                        studio.notify(
                            result === "verified"
                                ? "Verified the saved inference budget."
                                : "Inference budget created.",
                        );
                },
                sameProfile,
            ),
        });
    }
</script>

{#if unavailable}
    <p role="alert">
        Couldn’t check the inference budget. Refresh to try again.
    </p>
{:else if studio.connected && !studio.managed.error && (catalog?.inference_budget_unavailable || budget?.status === "unavailable")}
    <aside
        aria-label="Inference budget"
        class="flex min-w-0 flex-wrap items-center justify-between gap-3 rounded-lg border bg-card px-4 py-3 text-sm"
    >
        <div class="min-w-0 flex-1 basis-64" role="alert">
            <p class="font-medium">Request budget needs review</p>
            <p class="text-muted-foreground">
                New runs and requests using this budget are blocked. Active GPUs
                may still incur charges.
                {viewer
                    ? "Ask an operator to check active runs and the budget."
                    : "Check active runs and ask the operator to verify the balance."}
            </p>
        </div>
        {#if showReady}
            <a
                class="text-primary underline"
                href={resolve("/(app)/training?review=holds")}
            >
                Review runs
            </a>
        {/if}
    </aside>
{:else if valid && budget && (showReady || budget.status !== "ready" || empty)}
    <aside
        aria-label="Inference budget"
        class="flex min-w-0 flex-wrap items-center justify-between gap-3 rounded-lg border bg-card px-4 py-3 text-sm [overflow-wrap:anywhere]"
    >
        <div class="min-w-0 flex-1 basis-64">
            <p class="font-medium">
                {#if budget.status === "missing"}Set a request limit before
                    training
                {:else if budget.status === "paused"}Inference budget paused
                {:else if budget.status === "wrong_project"}Budget belongs to
                    another project
                {:else if empty}No serving requests left
                {:else}Inference budget{/if}
            </p>
            <p class="text-muted-foreground">
                {#if budget.status === "missing"}
                    {viewer ? "Ask an operator to create" : "Create"}
                    <strong>{budget.name}</strong>
                    for {catalog?.project}. GPU time has a separate limit.
                {:else if budget.status === "wrong_project"}
                    Ask the operator to update the compute profile. Choose a
                    budget for {catalog?.project}.
                {:else if budget.status === "paused"}
                    {viewer ? "Ask an operator to review" : "Review"}
                    {budget.name} for active sessions. Compute may still incur charges.
                {:else}
                    {budget.name} · {allowance?.remaining_requests?.toLocaleString() ??
                        "Unknown"} requests left
                    {#if empty && catalog?.save_after_evaluation}
                        · Save the model after evaluation to train without
                        serving.{/if}
                {/if}
            </p>
        </div>
        {#if !viewer && budget.status === "missing"}
            <ActionButton size="sm" action={create}>Set up budget</ActionButton>
        {:else if !viewer && budget.status !== "wrong_project"}
            <ActionButton
                size="sm"
                variant="outline"
                action={() =>
                    budget && openInferenceBudget(studio, budget.name)}
            >
                Review budget
            </ActionButton>
        {/if}
    </aside>
{/if}
