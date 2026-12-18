<!--
    @component
    An empty state: an optional icon, a title, an optional description and action.
-->
<script lang="ts">
    import type { Component, Snippet, ComponentProps } from "svelte";
    import ModelStack from "./model-stack.svelte";
    import TrainingFiles from "./training-files.svelte";
    import * as Empty from "#lib/components/ui/empty/index.js";

    interface Props {
        artwork?: ComponentProps<typeof ModelStack>["kind"] | "files";
        title: string;
        description?: string;
        /** A lucide icon component. */
        icon?: Component<{ class?: string }>;
        /** Content under the description, such as a button. */
        action?: Snippet;
    }

    let { artwork, title, description, icon: Icon, action }: Props = $props();
</script>

<Empty.Root
    class={artwork ? "studio-appear gap-4 px-2 py-9 sm:py-16" : "gap-3 p-6"}
>
    <Empty.Header class={artwork ? "max-w-md" : undefined}>
        {#if artwork === "files"}
            <TrainingFiles compact />
        {:else if artwork}
            <ModelStack kind={artwork} />
        {:else if Icon}
            <Empty.Media variant="icon"><Icon /></Empty.Media>
        {/if}
        <Empty.Title
            role="heading"
            aria-level={3}
            class={artwork
                ? "text-2xl leading-tight font-semibold tracking-tight"
                : "text-lg font-medium tracking-tight"}
        >
            {title}
        </Empty.Title>
        {#if description}
            <Empty.Description class={artwork ? "text-base" : undefined}>
                {description}
            </Empty.Description>
        {/if}
    </Empty.Header>
    {#if action}
        <Empty.Content
            class={artwork
                ? "[&_[data-slot=button]]:min-h-10 [&_[data-slot=button]]:rounded-lg [&_[data-slot=button]]:px-4"
                : undefined}
        >
            {@render action()}
        </Empty.Content>
    {/if}
</Empty.Root>
