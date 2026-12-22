<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { budgetFields } from "#lib/features/inference/budgets/forms.ts";
    import { openInferenceBudget } from "#lib/features/inference/open.ts";
    import type { InferenceBudget } from "#lib/features/inference/types.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { displayAccount, sameOwner } from "./customer-compute.ts";
    import { refreshManagedRuns, trainingProfile } from "./managed.ts";

    let { showReady = false }: { showReady?: boolean } = $props();
    const studio = useStudio();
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
        studio.openForm({
            title: "Set up inference budget",
            description: `${displayAccount(owner)} · ${project} · ${name}. This lifetime allowance covers requests. GPU time is separate. Saving starts no jobs.`,
            fields,
            submitLabel: "Create budget",
            onSubmit: async (values) => {
                if (
                    epoch !== studio.epoch ||
                    !valid ||
                    viewer ||
                    budget?.status !== "missing" ||
                    budget.name !== name ||
                    catalog?.project !== project ||
                    trainingProfile(catalog) !== pin
                ) {
                    throw new Error(
                        "The connection changed. Refresh and review the budget again.",
                    );
                }
                const result = await studio.api<InferenceBudget>(
                    "/v1/managed-runs/inference-budget",
                    {
                        method: "POST",
                        headers: { "X-Faraday-Profile-SHA256": pin },
                        body: JSON.stringify({ ...values, name, project }),
                    },
                );
                if (epoch !== studio.epoch || !studio.connected) return;
                if (
                    result?.config?.name !== name ||
                    result.config.project !== project
                ) {
                    throw new Error(
                        "Could not confirm the budget. Refresh before trying again.",
                    );
                }
                try {
                    await refreshManagedRuns(studio);
                } catch {
                    if (epoch === studio.epoch && studio.connected)
                        studio.notify(
                            "Budget saved. Refresh the connection to check it.",
                            true,
                        );
                    return;
                }
                if (epoch === studio.epoch && studio.connected)
                    studio.notify("Inference budget created.");
            },
        });
    }
</script>

{#if valid && budget && (showReady || budget.status !== "ready" || empty)}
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
                    {budget.name} before starting another run.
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
