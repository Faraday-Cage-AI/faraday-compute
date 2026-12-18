<!--
    @component
    The replies from a single paste with their receipt ids, or, when the replies could not
    be confirmed, the receipt ids to check in Inference. Text shows as typed, never as markup.
-->
<script lang="ts">
    import Identifier from "#lib/components/studio/identifier.svelte";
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
        <details>
            <summary class="cursor-pointer font-medium">
                Receipts to check ({view.ids.length})
            </summary>
            <ul
                class="mt-2 flex max-h-48 flex-col gap-2 overflow-y-auto text-xs"
            >
                {#each view.ids as id, i (id)}
                    <li>
                        {#if view.checkNumbers}Prompt {view.checkNumbers[i]} ·
                        {/if}<span class="font-mono break-all select-all">
                            {id}
                        </span>
                    </li>
                {/each}
            </ul>
        </details>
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
                    class="max-h-64 overflow-y-auto rounded-md bg-muted p-3 font-mono text-xs break-words whitespace-pre-wrap">{reply.text}</pre>
                <Identifier label="receipt" value={reply.id} />
            </section>
        {/each}
    </div>
{/if}
