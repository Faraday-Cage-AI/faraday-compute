<!--
    @component
    The replies from a single paste with their receipt ids, or, when the replies could not
    be confirmed, the receipt ids to check in Inference. Text shows as typed, never as markup.
-->
<script lang="ts">
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { batchView } from "./batch.ts";

    let { detail }: DetailViewProps = $props();

    const view = $derived(batchView(detail.params));
</script>

{#if view.kind === "receipts"}
    <div class="flex flex-col gap-3 text-sm">
        <p>
            Results could not be confirmed. Check Inference before submitting
            again.
        </p>
        {#if view.replies?.length || view.unsent}
            <p>
                {view.replies?.length ?? 0} confirmed · {view.ids.length} to check
                · {view.unsent ?? 0} unsent
            </p>
        {/if}
        <ul class="flex flex-col gap-1 font-mono text-xs">
            {#each view.ids as id, i (id)}
                <li>
                    {#if view.checkNumbers}Prompt {view.checkNumbers[i]} ·
                    {/if}<span>{id}</span>
                </li>
            {/each}
        </ul>
        {#if view.unsentNumbers?.length}
            <p>Unsent prompts · {view.unsentNumbers.join(", ")}</p>
        {/if}
    </div>
{/if}
{#if view.replies?.length}
    <div class="mt-3 flex flex-col gap-4">
        {#each view.replies as reply (reply.id)}
            <section class="flex flex-col gap-1.5">
                <h3 class="text-sm font-semibold">{reply.label}</h3>
                <pre
                    class="rounded-md bg-muted p-3 font-mono text-xs break-words whitespace-pre-wrap">{reply.text}</pre>
                <small class="font-mono text-xs text-muted-foreground">
                    {reply.id}
                </small>
            </section>
        {/each}
    </div>
{/if}
