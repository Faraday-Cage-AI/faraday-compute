<!--
    @component
    The tool calls a trace recorded, in order, each with its arguments and result. A
    single call starts expanded.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { json } from "#lib/format/index.ts";
    import type { TraceToolCall } from "./types.ts";

    let { calls }: { calls: readonly TraceToolCall[] | null | undefined } =
        $props();
</script>

{#if !calls?.length}
    <p class="text-sm text-muted-foreground">No tool calls captured.</p>
{:else}
    <section class="flex flex-col gap-2">
        <h3 class="text-sm font-medium">
            Recorded tool steps
            <span class="text-muted-foreground">· {calls.length}</span>
        </h3>
        <p class="text-sm text-muted-foreground">
            Selected arguments and returned results, in recorded order.
        </p>
        <ol class="flex flex-col gap-2">
            {#each calls as call, index (index)}
                <li class="rounded-md border">
                    <Collapsible.Root open={calls.length === 1}>
                        <Collapsible.Trigger
                            class="group/step flex w-full items-center gap-2 p-2 text-left text-sm"
                        >
                            <ChevronRightIcon
                                class="size-4 transition-transform group-data-[state=open]/step:rotate-90"
                            />
                            <span class="text-muted-foreground">
                                {index + 1}
                            </span>
                            <code class="font-mono">{call.name}</code>
                            <span class="ml-auto text-xs text-muted-foreground">
                                Recorded result
                            </span>
                        </Collapsible.Trigger>
                        <Collapsible.Content>
                            <div class="flex flex-col gap-2 border-t p-2">
                                {#if call.description}
                                    <p class="text-sm">{call.description}</p>
                                {/if}
                                <div class="grid gap-2 sm:grid-cols-2">
                                    <section
                                        class="flex min-w-0 flex-col gap-1"
                                    >
                                        <h4 class="text-xs font-medium">
                                            Arguments
                                        </h4>
                                        <CodeBlock
                                            code={json(call.arguments)}
                                        />
                                    </section>
                                    <section
                                        class="flex min-w-0 flex-col gap-1"
                                    >
                                        <h4 class="text-xs font-medium">
                                            Result
                                        </h4>
                                        <CodeBlock code={json(call.result)} />
                                    </section>
                                </div>
                            </div>
                        </Collapsible.Content>
                    </Collapsible.Root>
                </li>
            {/each}
        </ol>
    </section>
{/if}
