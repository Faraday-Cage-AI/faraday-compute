<script lang="ts">
    import KeyValue from "#lib/components/studio/key-value.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import Panel from "#lib/components/studio/panel.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import SearchIcon from "@lucide/svelte/icons/search";

    interface Props {
        title?: string;
    }

    let { title = "Plans" }: Props = $props();
</script>

<PageHeading {title}>
    {#snippet actions()}
        <button type="button">New plan</button>
    {/snippet}
</PageHeading>
<Panel title="Recent runs" count={3} level={3}>
    {#snippet action()}
        <button type="button">View all</button>
    {/snippet}
    <p>Panel body</p>
</Panel>
<EmptyState
    title="No models yet"
    description="Train a model to see it here."
    icon={SearchIcon}
>
    {#snippet action()}
        <button type="button">Start training</button>
    {/snippet}
</EmptyState>
<KeyValues entries={[["Owner", "ops"]]}>
    <KeyValue label="Status"><StatusBadge status="approved" /></KeyValue>
    <KeyValue label="Link"><a href="#runs">Runs</a></KeyValue>
</KeyValues>
