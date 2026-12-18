<script lang="ts">
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import KeyRoundIcon from "@lucide/svelte/icons/key-round";
    import { resolve } from "$app/paths";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeCard from "#lib/components/studio/code-card.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import Panel from "#lib/components/studio/panel.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import ApiExamplesPanel from "#lib/features/developer/api-examples-panel.svelte";
    import { openProviderSetup } from "#lib/features/developer/provider-setup.ts";
    import { developerCommands } from "#lib/features/developer/snippets.ts";
    import { newTraceCredential } from "#lib/features/traces/credentials/open.ts";
    import TraceCredentialsPanel from "#lib/features/traces/credentials/trace-credentials-panel.svelte";
    import {
        openTraceLinkedGuide,
        openTraceOtelGuide,
    } from "#lib/features/traces/guides/index.ts";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();
    const columns = developerCommands(window.location.origin);
</script>

{#snippet actions()}
    <div class="flex flex-wrap items-center gap-1">
        <McpLauncher setup />
        <Button variant="ghost" href={resolve("/(app)/inference")}>
            Try inference
        </Button>
        <Button
            variant="ghost"
            href="/docs"
            target="_blank"
            rel="external noreferrer"
        >
            API reference <span aria-hidden="true">↗</span>
        </Button>
    </div>
    <div class="flex flex-wrap items-center gap-2">
        <Button variant="outline" onclick={() => newTraceCredential(studio)}>
            <KeyRoundIcon data-icon="inline-start" />
            Connect an application
        </Button>
        <ActionButton
            variant="outline"
            action={() => openProviderSetup(studio)}
        >
            Set up model providers
        </ActionButton>
    </div>
{/snippet}

<div class="flex flex-col gap-4">
    <PageHeading title="Developer tools" {actions} />
    <ApiExamplesPanel />
    <Panel title="Trace integrations">
        <div class="flex flex-wrap gap-2">
            <Button
                variant="outline"
                onclick={() => openTraceLinkedGuide(studio)}
            >
                Connect services
            </Button>
            <Button
                variant="outline"
                onclick={() => openTraceOtelGuide(studio)}
            >
                Use OpenTelemetry
            </Button>
        </div>
    </Panel>
    <TraceCredentialsPanel />
    <details class="rounded-lg border bg-card">
        <summary class="cursor-pointer p-4 font-medium">CLI commands</summary>
        <div class="grid gap-4 px-4 pb-4 lg:grid-cols-2">
            {#each columns as cards, index (index)}
                <div class="flex min-w-0 flex-col gap-4">
                    {#each cards as card (card.title)}
                        <CodeCard
                            title={card.title}
                            description={card.description}
                            code={card.code}
                        />
                    {/each}
                </div>
            {/each}
        </div>
    </details>
</div>
