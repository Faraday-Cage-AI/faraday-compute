<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { validateInventoryModel } from "./inventory.ts";
    import { canCheckPrivateExport } from "./status.ts";
    import type { TrainedModel } from "./types.ts";
    import Recheck from "./recheck.svelte";

    let { fragment }: { fragment: string } = $props();
    const studio = useStudio();
    const link = $derived(
        /^#review=checkpoint\.([0-9a-f]{32})\.([1-9][0-9]{0,4})\.([0-9a-f]{64})$/.exec(
            fragment,
        ),
    );
    const epoch = studio.epoch;
    let model = $state<TrainedModel>();
    let dismissed = $state(false);
    let busy = $state(false);
    let issue = $state(false);
    const close = () => {
        dismissed = true;
    };
    onDestroy(close);
    const ready = $derived(
        studio.connected &&
            epoch === studio.epoch &&
            !!studio.workspace?.tenant &&
            studio.managed.catalog?.available &&
            !studio.managed.pending &&
            !studio.managed.refreshingProfile,
    );
    async function review() {
        if (!link || !ready || busy || dismissed || model) return;
        busy = true;
        issue = false;
        try {
            const id = link[1];
            const item = validateInventoryModel(
                await studio.api(`/v1/trained-models/${id}`),
            );
            if (!ready || dismissed) return;
            if (
                item.id !== id ||
                !canCheckPrivateExport(item, studio.managed.catalog)
            ) {
                issue = true;
                return;
            }
            model = item;
        } catch {
            issue = true;
        } finally {
            busy = false;
        }
    }
</script>

{#if !dismissed}
    {#if !link || Number(link[2]) > 86400}
        <p role="alert">Invalid evaluation link. Request a new quote in MCP.</p>
    {:else if model}
        <Recheck
            {model}
            scored={false}
            handoff={{ seconds: Number(link[2]), fingerprint: link[3], close }}
        />
    {:else}
        <section
            class="flex flex-wrap items-center gap-2 rounded-md border p-3 text-sm"
            aria-label="Evaluation from MCP"
        >
            <strong class="mr-auto">
                Saved checkpoint · Private evaluation
            </strong>
            <Button size="sm" disabled={!ready || busy} onclick={review}>
                {busy ? "Checking…" : "Review evaluation"}
            </Button>
            <Button size="sm" variant="outline" disabled={busy} onclick={close}>
                Dismiss
            </Button>
            {#if issue}
                <p class="w-full" role="alert">
                    This evaluation is unavailable. Open the model to check its
                    latest run.
                </p>
            {/if}
        </section>
    {/if}
{/if}
