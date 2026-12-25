<script lang="ts">
    import { onMount } from "svelte";
    import WeightDownload from "#lib/features/training/weight-download.svelte";
    import type { DownloadCommand } from "#lib/features/training/weight-download.ts";
    import WeightCommand from "#lib/features/training/weight-command.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import {
        managedDownloadLimit,
        sha256,
    } from "#lib/features/training/files.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        names,
        reviewAdapter,
        transferPrompt,
        type AdapterFile,
    } from "./adapter.ts";
    import { archiveSize } from "./storage.ts";
    import type { TrainedModel } from "./types.ts";

    let { model, current }: { model: TrainedModel; current: () => boolean } =
        $props();
    const studio = useStudio();
    let preview = $state.raw<Awaited<ReturnType<typeof reviewAdapter>> | null>(
        null,
    );
    let failed = $state(false);
    let showCheck = $state(false);
    let active = false;
    let command = $state.raw<DownloadCommand | null>(null);
    const ready = () => active && current();

    async function review() {
        failed = false;
        showCheck = false;
        preview = null;
        command = null;
        try {
            const reviewed = await reviewAdapter(studio, model);
            if (ready()) preview = reviewed;
        } catch {
            if (ready()) failed = true;
        }
    }

    async function copyCheck(report: NonNullable<typeof preview>) {
        if (!ready() || preview !== report) return;
        const text = transferPrompt(studio, report);
        if (!text) return;
        try {
            await copyText(studio, text, "MCP check copied");
        } catch {
            if (ready() && preview === report) showCheck = true;
        }
    }

    onMount(() => {
        active = true;
        void review();
        return () => {
            active = false;
        };
    });

    async function download(name: AdapterFile) {
        const reviewed = preview;
        if (!ready() || !reviewed) return;
        const info = reviewed.checkpoint.files[name];
        const path = "/v1/managed-runs/" + model.id + "/adapter/" + name;
        if (info.bytes > managedDownloadLimit) return;
        try {
            const blob = await studio.api<Blob>(path, {
                blob: true,
                timeoutMs: 120000,
            });
            if (
                blob.size !== info.bytes ||
                (await sha256(blob)) !== info.sha256
            )
                throw new Error();
            if (ready() && reviewed === preview) studio.saveBlob(blob, name);
        } catch {
            if (ready() && reviewed === preview) {
                preview = null;
                failed = true;
                command = null;
            }
        }
    }
</script>

<section
    class="grid min-w-0 gap-3 rounded-lg border p-3 text-sm"
    aria-label="LoRA export"
>
    {#if failed}
        <p role="alert">
            Couldn’t verify this adapter. Check access, the original base and
            the two LoRA files.
        </p>
        <ActionButton variant="outline" size="sm" action={review}>
            Check again
        </ActionButton>
    {:else if !preview}
        <p role="status">Checking the adapter against its base model…</p>
    {:else}
        {@const report = preview}
        {@const check = transferPrompt(studio, report)}
        {@const importCommand =
            'faraday managed import-adapter --base "$BASE" --source "$ADAPTER" --into "$DEST" --checkpoint-sha256 ' +
            report.checkpoint_sha256}
        <div>
            <h3 class="font-medium">PEFT LoRA · {archiveSize(report.size)}</h3>
            <p class="text-xs text-muted-foreground">
                Rank {report.rank} · {report.layers}
                {report.layers === 1 ? "layer" : "layers"} checked · For evaluation
            </p>
        </div>
        <p class="break-words">
            Save both files in one folder. Use {model.base_model ||
                "the original base"}
            <code class="text-xs">
                {report.checkpoint.base_sha256.slice(0, 12)}…
            </code>
        </p>
        {#each names as name (name)}
            {@const file = report.checkpoint.files[name]}
            <div
                class="flex min-w-0 flex-wrap items-center justify-between gap-1"
            >
                <div class="min-w-0">
                    <p class="font-mono text-xs break-all">{name}</p>
                    <p class="text-xs text-muted-foreground">
                        {archiveSize(file.bytes)}
                    </p>
                </div>
                {#if file.bytes > managedDownloadLimit}
                    <WeightDownload
                        path={"/v1/managed-runs/" +
                            model.id +
                            "/adapter/" +
                            name}
                        info={file}
                        label={name}
                        current={() => ready() && report === preview}
                        showCommand={(selected) => (command = selected)}
                    />
                {:else}
                    <ActionButton
                        size="sm"
                        variant="outline"
                        aria-label="Download {name}"
                        action={() => download(name)}
                    >
                        Download
                    </ActionButton>
                {/if}
            </div>
        {/each}
        {#if command}<WeightCommand {command} />{/if}
        <details class="min-w-0 text-xs">
            <summary class="cursor-pointer font-medium">
                SHA-256 checksums
            </summary>
            {#each [["Base", report.checkpoint.base_sha256], ["Checkpoint", report.checkpoint_sha256], ...names.map( (n) => [n, report.checkpoint.files[n].sha256] )] as entry (entry[0])}
                <p class="mt-2 break-all">{entry[0]}</p>
                <code class="break-all text-muted-foreground">{entry[1]}</code>
            {/each}
        </details>
        <details class="min-w-0 text-xs">
            <summary class="cursor-pointer font-medium">
                Import on another machine
            </summary>
            <p class="my-2">
                Set BASE to the original model folder, ADAPTER to the two files
                and DEST to a private folder. Preview the import first.
            </p>
            <CodeBlock
                code={importCommand}
                class="break-all whitespace-pre-wrap"
            />
            <ActionButton
                size="sm"
                variant="outline"
                class="mt-2"
                action={() =>
                    copyText(studio, importCommand, "Preview command copied")}
            >
                Copy preview command
            </ActionButton>
            <p class="mt-2">
                Check the destination. Add <code>--approve</code> with the
                returned <code>approval_digest</code> to copy the files.
            </p>
        </details>
        {#if check}
            <details class="min-w-0 text-xs">
                <summary class="cursor-pointer font-medium">
                    Check transfer destinations
                </summary>
                <p class="my-2">
                    Paste this check into your MCP client to see which S3 or
                    SFTP destinations accept this adapter. No files move.
                </p>
                <ActionButton
                    size="sm"
                    variant="outline"
                    action={() => copyCheck(report)}
                >
                    Copy MCP check
                </ActionButton>
                {#if showCheck}
                    <p role="status" class="my-2">
                        Clipboard unavailable. Copy the check below.
                    </p>
                    <CodeBlock
                        code={check}
                        class="break-all whitespace-pre-wrap"
                    />
                {/if}
            </details>
        {/if}
    {/if}
</section>
