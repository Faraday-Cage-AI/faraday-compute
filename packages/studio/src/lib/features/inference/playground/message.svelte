<!--
    @component
    One conversation message. A reply shows its timing, usage and token estimate when its
    request record arrived with it.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { servingRun } from "../model-labels.ts";
    import { cn } from "#lib/utils.js";
    import type { InferenceRequestRecord } from "../types.ts";
    import { inferenceMetrics } from "./playground.ts";

    interface Props {
        role: "user" | "assistant";
        content: string;
        record?: InferenceRequestRecord | null;
        showSession?: boolean;
    }

    let { role, content, record, showSession = false }: Props = $props();
    const studio = useStudio();
</script>

<article
    class={cn(
        "flex max-w-full flex-col gap-1 text-sm",
        role === "user" && "ml-auto max-w-[85%] rounded-lg bg-accent px-3 py-2",
    )}
>
    <div
        class={cn(
            "text-xs font-medium",
            role === "user" ? "text-foreground" : "text-muted-foreground",
        )}
    >
        {role === "user" ? "You" : "Model"}
    </div>
    <div class="break-words whitespace-pre-wrap">{content}</div>
    {#if record}
        {@const session = servingRun(studio, record.endpoint)}
        <div
            class="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground"
        >
            {#each inferenceMetrics(record, Boolean(session)) as metric (metric)}
                <span>{metric}</span>
            {/each}
            {#if session && showSession}
                <Button
                    size="sm"
                    variant="link"
                    class="h-auto px-0"
                    onclick={() => openManagedRun(studio, session, "charges")}
                >
                    Session costs
                </Button>
            {/if}
        </div>
    {/if}
    {#if record?.finish_reason === "length"}
        <p class="text-xs text-muted-foreground">
            Output reached the token limit and may be incomplete.
        </p>
    {/if}
</article>
