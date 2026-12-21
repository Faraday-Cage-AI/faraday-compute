<!--
    @component
    Under the run form's fields: the compute rate, the allowance the current time limits
    need, the tenant's remaining allowance and the request check.
-->
<script lang="ts">
    import type { FormValues } from "#lib/forms/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import { displayAccount } from "./customer-compute.ts";
    import ManagedAllowance from "./managed-allowance.svelte";
    import RunPreview from "./run-preview.svelte";
    import {
        draftReadyKey,
        runFormContext,
        runFormBudget,
        runFormCost,
        runFormMethod,
        runFormRateLabel,
    } from "./run-form.ts";

    interface Props {
        values: FormValues;
    }

    let { values }: Props = $props();

    const studio = useStudio();
    const context = runFormContext(studio.form);
    const cost = $derived(
        context
            ? runFormCost(
                  context.catalog,
                  values,
                  runFormMethod(values, context.draft),
              )
            : "",
    );
    const budget = $derived(
        context
            ? runFormBudget(
                  context.catalog,
                  values,
                  runFormMethod(values, context.draft),
              )
            : null,
    );
    function reduceAllowances() {
        const next = budget?.reduce;
        const live = studio.form?.state?.values;
        if (!next || !live || live !== values) return;
        live.max_training_usd = next.training;
        if (next.serving) live.max_serving_usd = next.serving;
    }
    const local = context?.catalog.execution === "local-qualification";
</script>

{#if context}
    <section
        aria-label="Run cost"
        class="flex flex-col gap-2 rounded-lg bg-muted/50 p-3 text-sm"
    >
        {#if context.catalog.customer_compute}
            <p class="font-medium">
                Runs on your account · {displayAccount(
                    context.catalog.customer_compute,
                )}
            </p>
        {/if}
        {#if budget}
            <div class="flex flex-wrap items-center justify-between gap-2">
                <strong>Compute hold {budget.hold}</strong>
                {#if budget.reduce}
                    <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        onclick={reduceAllowances}
                    >
                        Reduce hold to {budget.reduce.total}
                    </Button>
                {/if}
            </div>
            {#if budget.problem}
                <p role="alert" class="font-medium text-destructive">
                    {budget.problem}
                </p>
            {/if}
        {/if}
        <span class="font-medium">
            {runFormRateLabel(context.catalog, values.instance_type)}
        </span>
        <p role="status">{cost}</p>
        <small class="text-xs text-muted-foreground">
            {values.instance_type
                ? "Only the selected GPU will be used. "
                : context.catalog.compute_rate?.gpu_rates
                  ? "Lowest rate first, subject to capacity. "
                  : ""}Storage and shared infrastructure are separate.
        </small>
        {#if !local}
            <ManagedAllowance catalog={context.catalog} />
        {/if}
    </section>
    {#if !context.draft || values[draftReadyKey] === "ready"}
        <RunPreview {values} {context} />
    {/if}
{/if}
