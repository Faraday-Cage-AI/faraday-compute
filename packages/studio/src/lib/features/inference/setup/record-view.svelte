<!--
    @component
    A saved endpoint setup: its status, summary and the next step. A draft shows the host
    commands that preview and approve this exact version; a registered or withdrawn setup
    offers no further approval. Uses the shown record, and reads it when it is not loaded.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import CopyIcon from "@lucide/svelte/icons/copy";
    import DownloadIcon from "@lucide/svelte/icons/download";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { openInferenceSetups } from "../open.ts";
    import {
        copySetupCommand,
        downloadEndpoint,
        editSetup,
        openSavedSetup,
        openSetupHistory,
        openSetupPlan,
        setupOffers,
        setupStageLabel,
        setupState,
        useSetupEndpoint,
        withdrawSetup,
    } from "./setup.ts";
    import SetupSummary from "./setup-summary.svelte";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");
    const chat = setupState(studio);
    const record = $derived(
        chat.setupRecord?.id === id ? chat.setupRecord : null,
    );
    const offers = $derived.by(() => {
        if (!record) return null;
        try {
            return setupOffers(record);
        } catch {
            return null;
        }
    });

    let failure = $state("");

    onMount(() => {
        if (!record) void load();
    });

    async function load() {
        failure = "";
        try {
            await openSavedSetup(studio, id);
        } catch (error) {
            if (studio.epoch === epoch && studio.detail?.key === detail.key)
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }

    function download() {
        if (studio.detail?.key === detail.key) downloadEndpoint(studio);
    }
</script>

{#snippet disclosure(title: string)}
    <Collapsible.Trigger
        class={cn(
            buttonVariants({ variant: "ghost", size: "sm" }),
            "group/setup -ml-2.5",
        )}
    >
        <ChevronRightIcon
            data-icon="inline-start"
            class="transition-transform group-data-[state=open]/setup:rotate-90"
        />
        {title}
    </Collapsible.Trigger>
{/snippet}

{#if record && offers}
    {@const config = record.config}
    <div class="flex flex-col gap-4">
        <div class="flex flex-col gap-1">
            <div>
                <StatusBadge
                    status={setupStageLabel(offers.stage)}
                    tone={offers.stage === "registered" ? "good" : ""}
                />
            </div>
            <p class="text-xs text-muted-foreground">
                Saved {timestamp(record.updated_at)} · Workspace {record.tenant ??
                    ""}
            </p>
        </div>
        {#if record.registration_blocker}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Description>
                    {record.registration_blocker}
                </Alert.Description>
            </Alert.Root>
        {/if}
        <SetupSummary {config} budget={record.budget} />
        {#if offers.stage === "registered"}
            <section class="flex flex-col gap-2 rounded-md border p-3 text-sm">
                <strong class="font-medium">Registered on the host</strong>
                <p>
                    The destination is saved. Check credentials, connectivity
                    and the budget before sending.
                </p>
                <div>
                    <ActionButton
                        disabled={chat.pending}
                        action={() => useSetupEndpoint(studio)}
                    >
                        Use this endpoint
                    </ActionButton>
                </div>
            </section>
        {:else if offers.commands}
            <section class="flex flex-col gap-2 rounded-md border p-3 text-sm">
                <strong class="font-medium">Next: approve on the host</strong>
                <p>
                    Use the same installation, <code class="font-mono text-xs">
                        FARADAY_DATA_DIR
                    </code>
                    and
                    <code class="font-mono text-xs">FARADAY_TENANT</code> as
                    this Studio. Preview version {record.revision}, then approve
                    it after reviewing the destination and data permission.
                </p>
                <CodeBlock code={offers.commands.preview} />
                <div>
                    <ActionButton
                        variant="outline"
                        size="sm"
                        requiresConnection={false}
                        action={() => copySetupCommand(studio, "preview")}
                    >
                        <CopyIcon data-icon="inline-start" />
                        Copy preview command
                    </ActionButton>
                </div>
                <CodeBlock code={offers.commands.approve} />
                <div>
                    <ActionButton
                        variant="outline"
                        size="sm"
                        requiresConnection={false}
                        action={() => copySetupCommand(studio, "approve")}
                    >
                        <CopyIcon data-icon="inline-start" />
                        Copy approval command
                    </ActionButton>
                </div>
                <p class="text-xs text-muted-foreground">
                    These commands make no model request and create no cloud
                    resources. Registration keeps the name, destination and
                    limits fixed. Repeating approval returns the original
                    receipt without resetting usage.
                </p>
            </section>
        {:else}
            <p class="rounded-md border p-3 text-sm">
                This setup was withdrawn. Its old approval command will fail.
                Start a new setup when ready.
            </p>
        {/if}
        {#if config.aws}
            <p class="text-xs text-muted-foreground">
                Use the host’s AWS workload role or configured profile. The AWS
                connection check is available after registration.
            </p>
        {:else}
            <p class="text-xs text-muted-foreground">
                Set <code class="font-mono">{config.api_key_env ?? ""}</code> through
                the host’s secret manager. Never enter its value here.
            </p>
        {/if}
        <div class="flex flex-wrap gap-2">
            <ActionButton
                variant="outline"
                action={() => openSavedSetup(studio, record.id)}
            >
                Check status
            </ActionButton>
            {#if offers.edit}
                <ActionButton
                    variant="outline"
                    action={() => editSetup(studio, record)}
                >
                    Edit setup
                </ActionButton>
            {/if}
            {#if offers.withdraw}
                <ActionButton
                    variant="ghost"
                    class="text-destructive"
                    action={() => withdrawSetup(studio)}
                >
                    Withdraw setup
                </ActionButton>
            {/if}
            <ActionButton
                variant="ghost"
                action={() => openInferenceSetups(studio)}
            >
                Saved setups
            </ActionButton>
        </div>
        <Collapsible.Root>
            {@render disclosure("Version and history")}
            <Collapsible.Content class="flex flex-col gap-2 pt-2">
                <p class="text-xs text-muted-foreground">
                    Approval requires this exact digest. Editing invalidates
                    older commands.
                </p>
                <CodeBlock
                    code={record.digest}
                    class="break-all whitespace-pre-wrap"
                />
                <div>
                    <Button
                        variant="outline"
                        size="sm"
                        onclick={() => openSetupHistory(studio)}
                    >
                        View history
                    </Button>
                </div>
                <RawDetails value={record.receipt} title="Approval receipt" />
            </Collapsible.Content>
        </Collapsible.Root>
        <Collapsible.Root>
            {@render disclosure("Configuration and manual setup")}
            <Collapsible.Content class="flex flex-col gap-2 pt-2">
                <div class="flex flex-wrap gap-2">
                    <Button variant="outline" size="sm" onclick={download}>
                        <DownloadIcon data-icon="inline-start" />
                        Download endpoint.json
                    </Button>
                    {#if config.aws}
                        <ActionButton
                            variant="outline"
                            size="sm"
                            action={() => openSetupPlan(studio)}
                        >
                            Review AWS access plan
                        </ActionButton>
                    {/if}
                </div>
                <RawDetails value={config} title="Endpoint JSON" />
            </Collapsible.Content>
        </Collapsible.Root>
    </div>
{:else if record}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This setup cannot be shown.</Alert.Title>
        <Alert.Description>
            Reopen a valid saved setup before copying host commands.
        </Alert.Description>
    </Alert.Root>
{:else if failure}
    <div class="flex flex-col gap-3">
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>This setup could not be loaded.</Alert.Title>
            <Alert.Description>{failure}</Alert.Description>
        </Alert.Root>
        <div>
            <ActionButton variant="outline" action={load}>
                Try again
            </ActionButton>
        </div>
    </div>
{:else}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-16 w-full" />
    </div>
{/if}
