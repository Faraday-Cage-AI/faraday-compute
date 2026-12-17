<script lang="ts">
    import { useStudio } from "#lib/state/context.ts";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import * as Tabs from "#lib/components/ui/tabs/index.js";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import CheckIcon from "@lucide/svelte/icons/check";
    import CopyIcon from "@lucide/svelte/icons/copy";
    import TerminalIcon from "@lucide/svelte/icons/terminal";
    import { handoff, tasks, type Goal, type Format } from "./mcp.ts";

    let { goal = "auto", setup = false }: { goal?: Goal; setup?: boolean } =
        $props();
    const studio = useStudio();
    let open = $state(false);
    let selected = $state<Goal>("auto");
    let mode = $state("prompt");
    let format = $state<Format>("json");
    let copied = $state("");
    let failed = $state("");
    const config = $derived(
        handoff(
            window.location.origin,
            studio.workspaceId,
            studio.workspace?.tenant ?? "",
            selected,
        ),
    );
    const text = $derived(
        config ? (mode === "prompt" ? config.prompt : config[format]) : "",
    );
    function toggle(value: boolean) {
        if (value) {
            selected = goal;
            mode = setup ? "setup" : "prompt";
            copied = failed = "";
        }
        open = value;
    }
    async function copy() {
        const value = text;
        if (!value) return;
        copied = failed = "";
        try {
            await navigator.clipboard.writeText(value);
            copied = value;
        } catch {
            failed = value;
        }
    }
</script>

{#key studio.epoch}
    <Dialog.Root bind:open={() => open, toggle}>
        <Dialog.Trigger class={buttonVariants({ variant: "outline" })}>
            <TerminalIcon data-icon="inline-start" />{setup
                ? "Set up MCP"
                : "Use MCP"}
        </Dialog.Trigger>
        <Dialog.Content
            class="max-h-[90dvh] min-w-0 grid-cols-[minmax(0,1fr)] gap-4 overflow-y-auto sm:max-w-xl"
        >
            <Dialog.Header>
                <Dialog.Title>Faraday MCP</Dialog.Title>
                <Dialog.Description class="break-words">
                    Workspace · {studio.workspace?.workspace_name ??
                        studio.workspace?.tenant}
                    <span class="ml-1 font-mono text-xs">
                        ({studio.workspaceId})
                    </span>
                </Dialog.Description>
            </Dialog.Header>
            {#if config}
                <Tabs.Root bind:value={mode} class="min-w-0 gap-4">
                    <Tabs.List aria-label="MCP instructions">
                        <Tabs.Trigger value="prompt">
                            Ask your agent
                        </Tabs.Trigger>
                        <Tabs.Trigger value="setup">
                            Connect a client
                        </Tabs.Trigger>
                    </Tabs.List>
                    <Tabs.Content value="prompt" class="grid min-w-0 gap-3">
                        <label class="grid gap-1.5 font-medium">
                            What do you want to do?
                            <select
                                class="h-9 w-full min-w-0 rounded-md border border-input bg-background px-2 font-normal"
                                bind:value={selected}
                            >
                                {#each Object.entries(tasks) as [key, task] (key)}
                                    <option value={key}>{task[0]}</option>
                                {/each}
                            </select>
                        </label>
                        <p class="text-muted-foreground">
                            Paste this into a client connected to Faraday.
                        </p>
                        <div
                            class="rounded-lg border bg-muted p-3 text-sm leading-relaxed wrap-anywhere whitespace-pre-wrap select-text"
                        >
                            {config.prompt}
                        </div>
                    </Tabs.Content>
                    <Tabs.Content value="setup" class="grid min-w-0 gap-3">
                        <p>
                            Use a trusted client with <code>faraday-mcp</code> on
                            its PATH. Replace the file path with your private operator
                            token file. Never paste the token.
                        </p>
                        <p class="text-xs text-muted-foreground">
                            The token has operator access across workspaces.
                            This connection selects {studio.workspaceId}. Paid
                            starts require a separate spending limit.
                        </p>
                        <label
                            class="flex flex-wrap items-center gap-2 font-medium"
                        >
                            Client format
                            <select
                                class="h-8 rounded-md border border-input bg-background px-2 font-normal"
                                bind:value={format}
                            >
                                <option value="json">JSON</option><option
                                    value="toml"
                                >
                                    Codex TOML
                                </option>
                            </select>
                        </label>
                        <CodeBlock
                            class="max-h-56 wrap-anywhere whitespace-pre-wrap select-text"
                            code={config[format]}
                        />
                        <p class="text-xs text-muted-foreground">
                            Restart the client, then ask it to call <code>
                                next_step
                            </code> to check the connection.
                        </p>
                    </Tabs.Content>
                </Tabs.Root>
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <span role="status" class="text-xs text-muted-foreground">
                        {failed === text
                            ? "Select the text above to copy manually."
                            : copied === text
                              ? "Copied to clipboard."
                              : "No credentials included."}
                    </span>
                    <Button onclick={copy}>
                        {#if copied === text}<CheckIcon
                                data-icon="inline-start"
                            />{:else}<CopyIcon data-icon="inline-start" />{/if}
                        {mode === "prompt"
                            ? "Copy prompt"
                            : "Copy configuration"}
                    </Button>
                </div>
            {:else}
                <p role="alert">
                    Connect to Studio over HTTPS or localhost and check the
                    workspace before configuring MCP.
                </p>
            {/if}
        </Dialog.Content>
    </Dialog.Root>
{/key}
