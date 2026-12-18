<!--
    @component
    A summary figure: a label, a prominent value, an optional note and icon.
-->
<script lang="ts">
    import type { Component } from "svelte";
    import * as Card from "#lib/components/ui/card/index.js";

    interface Props {
        label: string;
        value: string | number;
        note?: string;
        /** A lucide icon component, shown beside the label. */
        icon?: Component<{ class?: string }>;
        compact?: boolean;
    }

    let { label, value, note, icon: Icon, compact = false }: Props = $props();
</script>

<Card.Root size="sm" class={compact ? "gap-2 max-sm:py-3" : "gap-2"}>
    <Card.Header
        class={compact
            ? "max-sm:flex max-sm:flex-col-reverse max-sm:gap-0.5 max-sm:px-2.5"
            : undefined}
    >
        <Card.Description
            class={compact ? "max-sm:text-xs max-sm:leading-4" : undefined}
        >
            {label}
        </Card.Description>
        {#if Icon}
            <Card.Action
                class={compact
                    ? "text-muted-foreground max-sm:hidden"
                    : "text-muted-foreground"}
                aria-hidden="true"
            >
                <Icon class="size-4" />
            </Card.Action>
        {/if}
        <Card.Title
            class="text-2xl font-semibold tabular-nums group-data-[size=sm]/card:text-2xl"
        >
            {value}
        </Card.Title>
    </Card.Header>
    {#if note}
        <Card.Content
            class={compact
                ? "text-xs text-muted-foreground max-sm:sr-only"
                : "text-xs text-muted-foreground"}
        >
            {note}
        </Card.Content>
    {/if}
</Card.Root>
