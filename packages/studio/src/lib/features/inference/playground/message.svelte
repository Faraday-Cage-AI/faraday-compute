<!--
    @component
    One conversation message. A reply shows its timing, usage and token estimate when its
    request record arrived with it.
-->
<script lang="ts">
    import { useStudio } from "#lib/state/context.ts";
    import { servingRun } from "../model-labels.ts";
    import { cn } from "#lib/utils.js";
    import type { InferenceRequestRecord } from "../types.ts";
    import { inferenceMetrics } from "./playground.ts";

    interface Props {
        role: "user" | "assistant";
        content: string;
        record?: InferenceRequestRecord | null;
    }

    let { role, content, record }: Props = $props();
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
        <div
            class="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground"
        >
            {#each inferenceMetrics(record, Boolean(servingRun(studio, record.endpoint))) as metric (metric)}
                <span>{metric}</span>
            {/each}
        </div>
    {/if}
    {#if record?.finish_reason === "length"}
        <p class="text-xs text-muted-foreground">
            Output reached the token limit and may be incomplete.
        </p>
    {/if}
</article>
