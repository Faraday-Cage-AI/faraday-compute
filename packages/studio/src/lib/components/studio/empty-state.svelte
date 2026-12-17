<!--
    @component
    An empty state: an optional icon, a title, an optional description and action.
-->
<script lang="ts">
    import type { Component, Snippet } from "svelte";
    import * as Empty from "#lib/components/ui/empty/index.js";

    interface Props {
        title: string;
        description?: string;
        /** A lucide icon component. */
        icon?: Component<{ class?: string }>;
        /** Content under the description, such as a button. */
        action?: Snippet;
    }

    let { title, description, icon: Icon, action }: Props = $props();
</script>

<Empty.Root class="gap-3 p-6">
    <Empty.Header>
        {#if Icon}
            <Empty.Media variant="icon"><Icon /></Empty.Media>
        {/if}
        <Empty.Title
            role="heading"
            aria-level={3}
            class="font-serif text-xl font-normal"
        >
            {title}
        </Empty.Title>
        {#if description}
            <Empty.Description>{description}</Empty.Description>
        {/if}
    </Empty.Header>
    {#if action}
        <Empty.Content>{@render action()}</Empty.Content>
    {/if}
</Empty.Root>
