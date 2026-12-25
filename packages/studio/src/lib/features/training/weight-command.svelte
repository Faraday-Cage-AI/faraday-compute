<script lang="ts">
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { DownloadCommand } from "./weight-download.ts";
    let { command }: { command: DownloadCommand } = $props();
    let panel: HTMLElement;
    $effect(() => {
        if (command) {
            panel.focus({ preventScroll: true });
            panel.scrollIntoView({ block: "nearest" });
        }
    });
    const studio = useStudio();
</script>

<section
    bind:this={panel}
    tabindex="-1"
    aria-label="Verified download command"
    class="grid min-w-0 scroll-my-2 gap-2 rounded-md border p-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <h4 class="font-medium">Download with curl</h4>
        <ActionButton
            size="sm"
            variant="outline"
            action={() =>
                copyText(studio, command.code, "Download command copied")}
        >
            Copy command
        </ActionButton>
    </div>
    <p class="font-mono text-xs break-all">{command.label}</p>
    <p class="text-xs text-muted-foreground">
        Run in a private folder with FARADAY_URL and FARADAY_API_TOKEN set. The
        command checks the size and SHA-256 before saving. Existing files stay
        untouched.
    </p>
    <CodeBlock
        code={command.code}
        class="max-h-52 min-w-0 break-all whitespace-pre-wrap"
    />
</section>
