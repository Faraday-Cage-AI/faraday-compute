<script lang="ts">
    // Mirror the cascade loaded by the workspace route.
    import "../../routes/layout.css";
    import "../../routes/(app)/studio.css";
    import * as Tabs from "#lib/components/ui/tabs/index.js";
</script>

<Tabs.Root value="first">
    <Tabs.List aria-label="Views">
        <Tabs.Trigger value="first">First</Tabs.Trigger>
        <Tabs.Trigger value="second">Second</Tabs.Trigger>
    </Tabs.List>
    <Tabs.Content value="first">First view</Tabs.Content>
    <Tabs.Content value="second">Second view</Tabs.Content>
</Tabs.Root>
