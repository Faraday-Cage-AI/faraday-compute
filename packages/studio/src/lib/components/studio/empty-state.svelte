<!--
    @component
    An empty state: an optional icon, a title, an optional description and action.
-->
<script lang="ts">
    import type { Component, Snippet, ComponentProps } from "svelte";
    import FieldDrawing from "./field-drawing.svelte";
    import * as Empty from "#lib/components/ui/empty/index.js";

    interface Props {
        artwork?: ComponentProps<typeof FieldDrawing>["kind"];
        title: string;
        description?: string;
        /** A lucide icon component. */
        icon?: Component<{ class?: string }>;
        /** Content under the description, such as a button. */
        action?: Snippet;
    }

    let { artwork, title, description, icon: Icon, action }: Props = $props();
</script>

<Empty.Root class={artwork ? "gap-4 px-2 py-9 sm:py-16" : "gap-3 p-6"}>
    <Empty.Header class={artwork ? "max-w-md" : undefined}>
        {#if artwork}
            <FieldDrawing kind={artwork} />
        {:else if Icon}
            <Empty.Media variant="icon"><Icon /></Empty.Media>
        {/if}
        <Empty.Title
            role="heading"
            aria-level={3}
            class={artwork
                ? "text-xl leading-snug font-medium tracking-tight"
                : "text-lg font-medium tracking-tight"}
        >
            {title}
        </Empty.Title>
        {#if description}
            <Empty.Description
                class={artwork
                    ? "max-w-[36ch] text-sm leading-relaxed"
                    : undefined}
            >
                {description}
            </Empty.Description>
        {/if}
    </Empty.Header>
    {#if action}
        <Empty.Content
            class={artwork
                ? "[&_[data-slot=button]]:min-h-9 [&_[data-slot=button]]:rounded-md [&_[data-slot=button]]:px-4"
                : undefined}
        >
            {@render action()}
        </Empty.Content>
    {/if}
</Empty.Root>
