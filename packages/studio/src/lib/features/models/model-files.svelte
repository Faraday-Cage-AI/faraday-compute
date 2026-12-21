<!--
    @component
    A model's verified files, merged model and LoRA adapter. Small files download and are
    saved only when they match the manifest; large ones get a download command.
-->
<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import * as Table from "#lib/components/ui/table/index.js";
    import {
        downloadManagedFile,
        downloadManagedManifest,
        managedDownloadCommand,
        managedDownloadLimit,
        type ManagedFile,
        type ManagedFiles,
    } from "#lib/features/training/files.ts";
    import { useStudio } from "#lib/state/context.ts";

    interface Props {
        files: ManagedFiles;
    }

    let { files }: Props = $props();

    const studio = useStudio();
    let command = $state("");

    async function download(file: ManagedFile) {
        if (file.bytes > managedDownloadLimit) {
            command = managedDownloadCommand(
                files.runId,
                file,
                studio.workspaceId,
            );
            return;
        }
        await downloadManagedFile(studio, files.runId, file);
    }
</script>

<section class="flex flex-col gap-3">
    <h3 class="text-sm font-medium">Model files</h3>
    <p class="text-xs text-muted-foreground">
        Weights for inference or a new training run. Optimizer state is not
        included.
    </p>
    {#each files.groups as group (group.group)}
        <h4 class="text-sm font-medium">{group.label}</h4>
        <Table.Root data-stacked>
            <Table.Header>
                <Table.Row>
                    <Table.Head>File</Table.Head>
                    <Table.Head>Size</Table.Head>
                    <Table.Head>
                        <span class="sr-only">Actions</span>
                    </Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each group.files as file (file.path)}
                    {@const large = file.bytes > managedDownloadLimit}
                    <Table.Row>
                        <Table.Cell
                            data-wide
                            class="font-mono text-xs break-all"
                        >
                            {file.name}
                        </Table.Cell>
                        <Table.Cell data-label="Size">
                            {(file.bytes / 1048576).toFixed(2)} MB
                        </Table.Cell>
                        <Table.Cell class="text-right">
                            <ActionButton
                                variant="ghost"
                                size="sm"
                                aria-label="{large
                                    ? 'Download command'
                                    : 'Download'} {file.path}"
                                action={() => download(file)}
                            >
                                {large ? "Download command" : "Download"}
                            </ActionButton>
                        </Table.Cell>
                    </Table.Row>
                {/each}
            </Table.Body>
        </Table.Root>
    {/each}
    <div>
        <ActionButton
            variant="ghost"
            size="sm"
            action={() => downloadManagedManifest(studio, files.runId)}
        >
            Download manifest
        </ActionButton>
    </div>
    {#if command}
        <p class="text-xs text-muted-foreground">
            Download large weights directly to disk using your configured API
            access.
        </p>
        <CodeBlock code={command} />
    {/if}
</section>
