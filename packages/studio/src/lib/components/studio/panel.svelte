<!--
    @component
    A titled card section. The title is a heading of `level`, with an optional count
    badge beside it and an optional action in the header.
-->
<script lang="ts">
    import type { Snippet } from "svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import { cn } from "#lib/utils.js";

    interface Props {
        title: string;
        /** Shown as a badge beside the title, such as the number of rows. */
        count?: number;
        /** Header content on the right, such as a button. */
        action?: Snippet;
        /** Heading level of the title. */
        level?: 2 | 3;
        class?: string;
        children: Snippet;
    }

    let {
        title,
        count,
        action,
        level = 2,
        class: className,
        children,
    }: Props = $props();
</script>

<Card.Root size="sm" class={cn("gap-3", className)}>
    <Card.Header
        class="items-center max-sm:flex max-sm:flex-col max-sm:items-stretch max-sm:gap-3"
    >
        <Card.Title>
            <svelte:element
                this={level === 3 ? "h3" : "h2"}
                class="flex items-center gap-2"
            >
                {title}
                {#if count !== undefined}
                    <Badge variant="secondary">{count}</Badge>
                {/if}
            </svelte:element>
        </Card.Title>
        {#if action}
            <Card.Action class="row-span-1">{@render action()}</Card.Action>
        {/if}
    </Card.Header>
    <Card.Content>{@render children()}</Card.Content>
</Card.Root>
