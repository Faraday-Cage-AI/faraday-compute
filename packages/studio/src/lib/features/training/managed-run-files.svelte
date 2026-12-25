<!--
    @component
    A run's model files from its verified manifest: the merged model and the LoRA
    adapter. Small files download after their size and SHA-256 are checked; large ones
    stream to disk or use a verified command.
-->
<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { archiveSize } from "#lib/features/models/storage.ts";
    import WeightDownload from "./weight-download.svelte";
    import type { DownloadCommand } from "#lib/features/training/weight-download.ts";
    import WeightCommand from "./weight-command.svelte";
    import * as Table from "#lib/components/ui/table/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        downloadManagedFile,
        downloadManagedManifest,
        managedFilePath,
        currentManagedFile,
        managedDownloadLimit,
        type ManagedFiles,
    } from "./files.ts";

    interface Props {
        files: ManagedFiles;
    }

    let { files }: Props = $props();

    const studio = useStudio();
    let command = $state.raw<DownloadCommand | null>(null);
</script>

<section aria-label="Model files" class="flex flex-col gap-3">
    <h3 class="text-sm font-medium">Model files</h3>
    <p class="text-sm text-muted-foreground">
        Weights for inference or a new training run. Optimizer state is not
        included.
    </p>
    {#each files.groups as group (group.group)}
        <h4 class="text-sm font-medium">{group.label}</h4>
        <Table.Root data-stacked aria-label={group.label}>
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
                            {archiveSize(file.bytes)}
                        </Table.Cell>
                        <Table.Cell class="text-right">
                            {#if large}
                                <WeightDownload
                                    path={managedFilePath(files.runId, file)}
                                    info={file}
                                    label={file.path}
                                    current={() =>
                                        currentManagedFile(
                                            studio,
                                            files.runId,
                                            file,
                                        )}
                                    showCommand={(selected) =>
                                        (command = selected)}
                                />
                            {:else}
                                <ActionButton
                                    variant="ghost"
                                    size="sm"
                                    aria-label="Download {file.path}"
                                    action={() =>
                                        downloadManagedFile(
                                            studio,
                                            files.runId,
                                            file,
                                        )}
                                >
                                    Download
                                </ActionButton>
                            {/if}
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
        <WeightCommand {command} />
    {/if}
</section>
