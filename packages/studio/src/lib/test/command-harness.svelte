<script lang="ts">
    import * as Command from "#lib/components/ui/command/index.js";
</script>

<Command.Root>
    <Command.Input placeholder="Search pages" />
    <Command.List>
        <Command.Empty>No results found.</Command.Empty>
        <Command.Group heading="Pages">
            <Command.Item>Deployments</Command.Item>
            <Command.Item>Datasets</Command.Item>
            <Command.Item>Training</Command.Item>
        </Command.Group>
    </Command.List>
</Command.Root>
