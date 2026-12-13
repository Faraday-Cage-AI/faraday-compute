<!--
    @component
    The model revisions and chat templates a comparison recorded, collapsed. Renders
    nothing when the plan has none.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { cn } from "#lib/utils.js";
    import type { ComparisonPlan } from "./types.ts";

    let { plan }: { plan: ComparisonPlan } = $props();
</script>

{#if plan.model_contracts}
    <Collapsible.Root>
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/contracts -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/contracts:rotate-90"
            />
            Models and templates
        </Collapsible.Trigger>
        <Collapsible.Content class="flex flex-col gap-2 pt-2 text-sm">
            {#each Object.entries(plan.model_contracts) as [name, contract] (name)}
                <div class="flex flex-col gap-0.5 rounded-lg border p-2">
                    <strong class="font-medium">
                        {name} · {contract.model_revision}
                    </strong>
                    <small class="text-xs text-muted-foreground">
                        {contract.chat_template_ref || "Template not recorded"}
                    </small>
                    {#if contract.chat_template_sha256}
                        <code class="font-mono text-xs break-all">
                            {contract.chat_template_sha256}
                        </code>
                    {/if}
                </div>
            {/each}
            <p class="text-xs text-muted-foreground">
                {plan.template_evidence} Keep the same template, protocol and generation
                settings when comparing a base model with a trained model.
            </p>
        </Collapsible.Content>
    </Collapsible.Root>
{/if}
