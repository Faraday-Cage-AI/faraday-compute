<script lang="ts">
    import BoxIcon from "@lucide/svelte/icons/box";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Empty from "#lib/components/ui/empty/index.js";
    import { Spinner } from "#lib/components/ui/spinner/index.js";
    import { workspaceGate } from "#lib/session/gate.ts";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();
    const gate = $derived(workspaceGate(studio));
</script>

<section
    aria-labelledby="workspace-gate-title"
    aria-busy={gate.busy}
    class="flex justify-center py-6 md:py-16"
>
    <Empty.Root
        class="max-w-lg flex-none rounded-xl border bg-card p-8 md:p-10"
    >
        <Empty.Header>
            <Empty.Media variant="icon">
                <BoxIcon />
            </Empty.Media>
            <Empty.Title>
                <h2 id="workspace-gate-title">{gate.title}</h2>
            </Empty.Title>
            <Empty.Description role="status">
                {gate.description}
            </Empty.Description>
        </Empty.Header>
        <Empty.Content>
            {#if gate.busy}
                <Spinner aria-hidden="true" class="size-5" />
            {:else}
                <div class="flex flex-wrap justify-center gap-2">
                    {#each gate.actions as action (action.action)}
                        <Button
                            variant={action.primary ? "default" : "outline"}
                            onclick={() =>
                                void studio.gateAction(action.action)}
                        >
                            {action.label}
                        </Button>
                    {/each}
                </div>
            {/if}
        </Empty.Content>
    </Empty.Root>
</section>
