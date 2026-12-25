<script lang="ts">
    import { onDestroy } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import type { ManagedFileInfo } from "./files.ts";
    import {
        type DownloadCommand,
        WeightError,
        diskPicker,
        saveWeight,
        weightCommand,
    } from "./weight-download.ts";

    let {
        path,
        info,
        label,
        current,
        showCommand,
    }: {
        path: string;
        info: ManagedFileInfo;
        label: string;
        current: () => boolean;
        showCommand: (command: DownloadCommand) => void;
    } = $props();
    const studio = useStudio();
    const picker = typeof window === "undefined" ? undefined : diskPicker();
    let transfer = $state<AbortController | null>(null);
    let bytes = $state(0);
    let message = $state("");
    let failure = $state("");
    onDestroy(() => transfer?.abort());

    function command() {
        if (!current())
            throw new Error("Reopen the model to verify this file.");
        showCommand({
            label,
            code: weightCommand(
                { path, bytes: info.bytes, sha256: info.sha256 },
                studio.workspaceId,
            ),
        });
    }

    async function save() {
        if (!picker || transfer) return;
        bytes = 0;
        message = failure = "";
        const control = new AbortController();
        transfer = control;
        try {
            const saved = await saveWeight(
                studio,
                { path, bytes: info.bytes, sha256: info.sha256 },
                picker,
                control.signal,
                current,
                (value) => (bytes = value),
            );
            if (saved && current()) message = "Saved and verified";
        } catch (error) {
            if (!current()) return;
            if (control.signal.aborted) message = "Download canceled";
            else
                failure =
                    error instanceof WeightError
                        ? error.message
                        : "Download interrupted. Try again or use the command.";
        } finally {
            transfer = null;
        }
    }
</script>

<div class="flex min-w-0 flex-col items-end gap-1 whitespace-normal">
    {#if transfer}
        <div class="flex flex-wrap items-center justify-end gap-2">
            <progress
                class="h-2 w-20"
                max={info.bytes}
                value={bytes}
                aria-label="Saving {label}"
            ></progress>
            <span class="text-xs tabular-nums" role="status">
                {bytes === info.bytes
                    ? "Verifying…"
                    : Math.floor((bytes * 100) / info.bytes) + "%"}
            </span>
            <Button
                variant="outline"
                size="sm"
                disabled={bytes === info.bytes}
                aria-label="Cancel download {label}"
                onclick={() => transfer?.abort()}
            >
                Cancel
            </Button>
        </div>
    {:else}
        <div class="flex flex-wrap justify-end gap-1">
            {#if picker}<ActionButton
                    size="sm"
                    variant="outline"
                    aria-label="Save to disk {label}"
                    action={save}
                >
                    Save to disk
                </ActionButton>{/if}
            <ActionButton
                size="sm"
                variant="ghost"
                aria-label="Download command {label}"
                action={command}
            >
                Command
            </ActionButton>
        </div>
        {#if message}<span role="status" class="text-xs text-muted-foreground">
                {message}
            </span>{/if}
        {#if failure}<span
                role="alert"
                class="max-w-56 text-xs text-destructive"
            >
                {failure}
            </span>{/if}
    {/if}
</div>
