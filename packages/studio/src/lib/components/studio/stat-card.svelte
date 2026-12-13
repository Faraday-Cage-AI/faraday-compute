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
    }

    let { label, value, note, icon: Icon }: Props = $props();
</script>

<Card.Root size="sm" class="gap-2">
    <Card.Header>
        <Card.Description>{label}</Card.Description>
        {#if Icon}
            <Card.Action class="text-muted-foreground" aria-hidden="true">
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
        <Card.Content class="text-xs text-muted-foreground">
            {note}
        </Card.Content>
    {/if}
</Card.Root>
