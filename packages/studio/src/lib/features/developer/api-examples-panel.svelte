<!--
    @component
    Synthetic API requests built from this instance's OpenAPI document: pick a task and
    an example, then copy or download the JSON and copy the matching cURL command. Nothing
    is submitted and no credential enters the examples.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import CopyIcon from "@lucide/svelte/icons/copy";
    import DownloadIcon from "@lucide/svelte/icons/download";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import Panel from "#lib/components/studio/panel.svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Toggle } from "#lib/components/ui/toggle/index.js";
    import * as ToggleGroup from "#lib/components/ui/toggle-group/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import {
        afterSending,
        apiExample,
        apiExampleRoutes,
        apiExampleSelection,
        requestJson,
        requestLimit,
        responseCodes,
        variantLabel,
    } from "./api-examples.ts";
    import { copyText } from "./clipboard.ts";

    const studio = useStudio();
    const selection = apiExampleSelection(studio);

    const example = $derived(
        apiExample(
            {
                workspace: studio.workspace,
                apiPaths: studio.apiPaths,
                schemas: studio.schemas,
            },
            selection,
        ),
    );

    function download(file: string, body: string) {
        studio.saveBlob(new Blob([body], { type: "application/json" }), file);
        studio.notify("Request JSON downloaded. Nothing submitted.");
    }
</script>

<Panel title="API examples">
    {#snippet action()}
        <Badge variant="outline">Synthetic examples</Badge>
    {/snippet}
    {#if !example}
        <div class="flex flex-col items-start gap-3">
            <p class="text-sm text-muted-foreground">
                {studio.workspace
                    ? "Refresh this workspace to load request examples from the API."
                    : "Connect to load this instance’s API examples."}
            </p>
            {#if studio.workspace}
                <Button
                    variant="outline"
                    href="/docs"
                    target="_blank"
                    rel="external noreferrer"
                >
                    Open API reference <span aria-hidden="true">↗</span>
                </Button>
            {:else}
                <Button
                    variant="outline"
                    onclick={() => studio.requireConnection()}
                >
                    Connect
                </Button>
            {/if}
        </div>
    {:else}
        {@const item = example}
        <div class="flex flex-col gap-4">
            <ToggleGroup.Root
                type="single"
                variant="outline"
                aria-label="API task"
                spacing={2}
                class="grid w-full grid-cols-2 gap-2 sm:flex sm:flex-wrap"
                bind:value={
                    () => selection.route,
                    (value) => {
                        if (value) selection.route = value;
                    }
                }
            >
                {#each apiExampleRoutes as route, index (route.key)}
                    <ToggleGroup.Item
                        value={route.key}
                        class="h-auto min-h-10 min-w-0 justify-start whitespace-normal data-[state=on]:border-primary/30 data-[state=on]:bg-accent data-[state=on]:text-primary max-sm:self-stretch"
                    >
                        <span
                            aria-hidden="true"
                            class="font-mono text-xs text-muted-foreground max-sm:hidden"
                        >
                            0{index + 1}
                        </span>
                        {route.label}
                    </ToggleGroup.Item>
                {/each}
            </ToggleGroup.Root>
            <div class="grid gap-6 lg:grid-cols-2">
                <div class="flex min-w-0 flex-col gap-3">
                    <div class="flex items-center gap-2">
                        <Badge variant="secondary">POST</Badge>
                        <code class="text-sm">{item.route.path}</code>
                    </div>
                    {#if item.variants.length > 1}
                        <ToggleGroup.Root
                            type="single"
                            variant="outline"
                            size="sm"
                            aria-label="Example type"
                            class="flex-wrap"
                            bind:value={
                                () => item.variant,
                                (value) => {
                                    if (value)
                                        selection.variants[item.route.key] =
                                            value;
                                }
                            }
                        >
                            {#each item.variants as [key, sample] (key)}
                                <ToggleGroup.Item value={key}>
                                    {variantLabel(key, sample)}
                                </ToggleGroup.Item>
                            {/each}
                        </ToggleGroup.Root>
                    {/if}
                    <p class="text-sm">{item.sample.description}</p>
                    <KeyValues
                        entries={[
                            [
                                "Credential",
                                item.application
                                    ? "Scoped application token"
                                    : "Operator token",
                            ],
                            ["Request limit", requestLimit(item)],
                            ["Tenant", studio.workspace?.tenant],
                        ]}
                    />
                    <p class="text-xs text-muted-foreground">
                        {item.application
                            ? "Match the application’s approved policy to this synthetic example. The token cannot browse records or import datasets."
                            : "This operation needs operator access. An application capture token cannot import data."}
                        Company sign-in in this browser does not sign in a script.
                    </p>
                    <div class="flex flex-col gap-1 rounded-md border p-3">
                        <strong class="text-sm font-medium">
                            After you send it
                        </strong>
                        <p class="text-sm text-muted-foreground">
                            {afterSending(item)}
                        </p>
                    </div>
                    <Collapsible.Root>
                        <Collapsible.Trigger
                            class={cn(
                                buttonVariants({
                                    variant: "ghost",
                                    size: "sm",
                                }),
                                "group/fields -ml-2.5",
                            )}
                        >
                            <ChevronRightIcon
                                data-icon="inline-start"
                                class="transition-transform group-data-[state=open]/fields:rotate-90"
                            />
                            Required fields & responses
                        </Collapsible.Trigger>
                        <Collapsible.Content class="flex flex-col gap-2 pt-2">
                            <ul
                                aria-label="Required fields"
                                class="flex flex-wrap gap-x-2 gap-y-1 text-xs"
                            >
                                {#each item.required as field (field)}
                                    <li><code>{field}</code></li>
                                {/each}
                            </ul>
                            <p class="text-xs text-muted-foreground">
                                {responseCodes(item)} Full nested fields and constraints
                                are in the
                                <a
                                    href="/docs"
                                    target="_blank"
                                    rel="external noreferrer"
                                    class="underline underline-offset-4"
                                >
                                    API reference
                                </a>.
                            </p>
                        </Collapsible.Content>
                    </Collapsible.Root>
                    {#if item.application}
                        <p class="text-xs text-muted-foreground">
                            Reuse this example for retries. Reload for a new ID
                            and timestamp.
                        </p>
                    {/if}
                </div>
                <div class="flex min-w-0 flex-col gap-3">
                    <div
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        <h3 class="font-mono text-sm font-medium">
                            {item.route.file}
                        </h3>
                        <div class="flex flex-wrap gap-2">
                            <ActionButton
                                variant="ghost"
                                size="sm"
                                requiresConnection={false}
                                action={() =>
                                    copyText(
                                        studio,
                                        requestJson(item),
                                        "Request JSON copied. Nothing submitted.",
                                    )}
                            >
                                <CopyIcon data-icon="inline-start" />
                                Copy JSON
                            </ActionButton>
                            <Button
                                variant="outline"
                                size="sm"
                                onclick={() =>
                                    download(
                                        item.route.file,
                                        requestJson(item),
                                    )}
                            >
                                <DownloadIcon data-icon="inline-start" />
                                Download JSON
                            </Button>
                        </div>
                    </div>
                    <details class="rounded-lg border text-sm">
                        <summary class="cursor-pointer px-3 py-2 font-medium">
                            View request JSON
                        </summary>
                        <CodeBlock
                            class="max-h-60 rounded-t-none"
                            code={requestJson(item)}
                        />
                    </details>
                    <div
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        <h3 class="text-sm font-medium">
                            Send from your terminal
                        </h3>
                        <ActionButton
                            variant="ghost"
                            size="sm"
                            requiresConnection={false}
                            action={() =>
                                copyText(
                                    studio,
                                    item.curl,
                                    "cURL copied. Download the matching JSON before running it.",
                                )}
                        >
                            <CopyIcon data-icon="inline-start" />
                            Copy cURL
                        </ActionButton>
                    </div>
                    <div>
                        <Toggle
                            variant="outline"
                            size="sm"
                            bind:pressed={selection.access}
                        >
                            Cloudflare service headers: {selection.access
                                ? "on"
                                : "off"}
                        </Toggle>
                    </div>
                    <p class="text-xs text-muted-foreground">
                        Use HTTPS. Cloudflare headers require an approved
                        Service Auth policy and token.
                    </p>
                    <details class="rounded-lg border text-sm">
                        <summary class="cursor-pointer px-3 py-2 font-medium">
                            View cURL command
                        </summary>
                        <CodeBlock
                            class="max-h-60 rounded-t-none"
                            code={item.curl}
                        />
                    </details>
                </div>
            </div>
            <p class="text-xs text-muted-foreground">
                Review permissions and retention before using company data.
            </p>
        </div>
    {/if}
</Panel>
