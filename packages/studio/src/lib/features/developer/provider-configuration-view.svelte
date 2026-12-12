<!--
    @component
    The validated comparison configuration: each target's endpoint and credential
    variable, the `targets.json` download and the commands that run the comparison.
-->
<script lang="ts">
    import DownloadIcon from "@lucide/svelte/icons/download";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        downloadProviderConfiguration,
        openProviderSetup,
    } from "./provider-setup.ts";
    import { compareCommands } from "./snippets.ts";
    import type { ComparisonConfiguration } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const configuration = $derived(
        studio.providerConfiguration as ComparisonConfiguration | null,
    );

    function download() {
        if (studio.detail?.key === detail.key)
            downloadProviderConfiguration(studio);
    }
</script>

<div class="flex flex-col gap-4">
    {#if configuration}
        <p class="text-sm text-muted-foreground">
            Save this file next to your test suite. Set the credential variables
            on the machine that will run the comparison.
        </p>
        <ul class="flex flex-col gap-2">
            {#each configuration.targets as target, index (index)}
                <li class="flex flex-col gap-1 rounded-md border p-3 text-sm">
                    <strong class="font-medium">
                        {target.name}{target.name ===
                        configuration.source_target
                            ? " · Reference"
                            : ""}
                    </strong>
                    <small class="text-xs text-muted-foreground">
                        {target.model} · {target.model_revision}
                    </small>
                    <p class="font-mono text-xs break-all">
                        {target.base_url}/chat/completions
                    </p>
                    <small class="text-xs text-muted-foreground">
                        Credential variable: <code>{target.api_key_env}</code>
                    </small>
                </li>
            {/each}
        </ul>
        <div class="flex flex-wrap gap-2">
            <Button onclick={download}>
                <DownloadIcon data-icon="inline-start" />
                Download targets.json
            </Button>
            <ActionButton
                variant="outline"
                action={() => openProviderSetup(studio)}
            >
                Edit choices
            </ActionButton>
        </div>
        <p class="text-xs text-muted-foreground">
            No provider credentials were read and no models were called. Confirm
            model availability, pricing and data permissions before running.
            Token and request limits are not a dollar spending cap.
        </p>
        <CodeBlock code={compareCommands} />
        <RawDetails value={configuration} title="Configuration JSON" />
    {:else}
        <p class="text-sm text-muted-foreground">
            Set up model providers to prepare a new configuration.
        </p>
        <div>
            <ActionButton action={() => openProviderSetup(studio)}>
                Set up model providers
            </ActionButton>
        </div>
    {/if}
</div>
