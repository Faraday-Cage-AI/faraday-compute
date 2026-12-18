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

    let {
        goal = "auto",
        setup = false,
        palette = false,
        quiet = false,
        runId,
    }: {
        goal?: Goal;
        setup?: boolean;
        palette?: boolean;
        quiet?: boolean;
        runId?: string;
    } = $props();
    const studio = useStudio();
    let epoch = $state<number>();
    let reveal = $state(false);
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
            runId,
        ),
    );
    const text = $derived(
        config ? (mode === "prompt" ? config.prompt : config[format]) : "",
    );
    export function show(task: Goal) {
        selected = task;
        mode = setup ? "setup" : "prompt";
        copied = failed = "";
        reveal = false;
        epoch = studio.epoch;
    }
    function toggle(value: boolean) {
        if (value) show(goal);
        else epoch = undefined;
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
            if (text === value) reveal = true;
        }
    }
</script>

{#key studio.epoch}
    <Dialog.Root
        bind:open={() => epoch !== undefined && epoch === studio.epoch, toggle}
    >
        {#if !palette}
            <Dialog.Trigger
                class={buttonVariants(
                    setup
                        ? { variant: "default", class: "rounded-full px-4" }
                        : quiet
                          ? { variant: "ghost", size: "sm" }
                          : { variant: "outline" },
                )}
            >
                <TerminalIcon data-icon="inline-start" />{setup
                    ? "Set up MCP"
                    : "Use MCP"}
            </Dialog.Trigger>
        {/if}
        <Dialog.Content
            class="max-h-[90dvh] min-w-0 grid-cols-[minmax(0,1fr)] gap-4 overflow-y-auto sm:max-w-xl"
        >
            <Dialog.Header>
                <Dialog.Title
                    class="font-sans text-2xl font-semibold tracking-tight"
                >
                    Faraday MCP
                </Dialog.Title>
                <Dialog.Description class="wrap-anywhere">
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
                            Task
                            <select
                                class="h-9 w-full min-w-0 rounded-md border border-input bg-background px-2 font-normal"
                                bind:value={selected}
                            >
                                {#each Object.entries(tasks) as [key, task] (key)}
                                    <option value={key}>{task[0]}</option>
                                {/each}
                            </select>
                        </label>
                        <div class="grid gap-2 rounded-lg bg-muted/65 p-4">
                            <p class="text-base leading-relaxed">
                                {config.request}
                            </p>
                            <p
                                class="flex items-center gap-1 text-sm text-muted-foreground"
                            >
                                <CheckIcon class="size-4 text-success" />
                                Read only · No model calls or charges
                            </p>
                        </div>
                        {#if config.args.run_id}
                            <p class="text-sm text-muted-foreground">
                                Run ID
                                <code
                                    class="mt-1 block break-all text-foreground"
                                >
                                    {config.args.run_id}
                                </code>
                            </p>
                        {:else}
                            <p class="text-sm text-muted-foreground">
                                Paste into your client or use
                                <code class="text-foreground">
                                    faraday-{selected}
                                </code>.
                            </p>
                        {/if}
                        <details bind:open={reveal}>
                            <summary class="cursor-pointer font-medium">
                                Full prompt
                            </summary>
                            <div
                                class="mt-2 rounded-lg border p-3 leading-relaxed wrap-anywhere whitespace-pre-wrap select-text"
                            >
                                {config.prompt}
                            </div>
                        </details>
                    </Tabs.Content>
                    <Tabs.Content value="setup" class="grid min-w-0 gap-3">
                        <ol class="list-decimal space-y-1 pl-5 text-sm">
                            <li>
                                Install <code>faraday-mcp</code> on the client's PATH.
                            </li>
                            <li>
                                Copy the configuration into a trusted client.
                            </li>
                            <li>
                                Replace the token file path and restart the
                                client.
                            </li>
                        </ol>
                        <p
                            class="text-xs leading-relaxed text-muted-foreground"
                        >
                            Never paste a token. It has operator access across
                            workspaces. Paid starts require a separate spending
                            limit.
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
                            Ask the client to call <code> next_step </code> to check
                            the connection.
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
                    <Button
                        onclick={copy}
                        class="rounded-full bg-foreground px-4 text-background hover:bg-foreground/85"
                    >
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
