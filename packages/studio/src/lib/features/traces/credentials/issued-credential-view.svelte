<!--
    @component
    A just-issued application credential: its secret, shown this once, and the steps that
    connect a service. The secret stays in this view and is gone once it closes.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import CopyIcon from "@lucide/svelte/icons/copy";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { Label } from "#lib/components/ui/label/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { TraceCredential } from "../types.ts";
    import ConnectionSteps from "./connection-steps.svelte";
    import {
        openTraceCredential,
        takeIssuedCredential,
        withoutSecret,
    } from "./open.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const uid = $props.id();

    let ready = $state(false);
    let record = $state<TraceCredential | null>(null);
    let secret = $state("");

    onMount(() => {
        const issued = takeIssuedCredential(studio, detail.params?.id ?? "");
        if (issued) {
            secret = issued.token;
            record = withoutSecret(issued);
        }
        ready = true;
    });

    async function copySecret() {
        if (!secret)
            throw new Error(
                "The secret is no longer available. Create a replacement.",
            );
        await copyText(
            studio,
            secret,
            "Credential copied. Store it in your service's secret manager.",
        );
    }
</script>

{#if !ready}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-9 w-full" />
    </div>
{:else if !record}
    <div class="flex flex-col gap-3">
        <Alert.Root>
            <TriangleAlertIcon />
            <Alert.Title>
                The secret is no longer available. Create a replacement.
            </Alert.Title>
        </Alert.Root>
        <div>
            <Button
                variant="outline"
                onclick={() =>
                    openTraceCredential(studio, {
                        id: detail.params?.id ?? "",
                    })}
            >
                Manage
            </Button>
        </div>
    </div>
{:else}
    {@const credential = record}
    <div class="flex flex-col gap-5">
        <p class="text-sm">
            This is the only time the secret is shown. Store it before closing.
            The server keeps a hash; it cannot recover the secret.
        </p>
        <div class="flex flex-col gap-2">
            <Label for="{uid}-secret">Application credential</Label>
            <div class="flex flex-wrap gap-2">
                <Input
                    id="{uid}-secret"
                    type="password"
                    readonly
                    autocomplete="off"
                    value={secret}
                    class="min-w-0 flex-1 font-mono"
                />
                <ActionButton
                    variant="outline"
                    requiresConnection={false}
                    action={copySecret}
                >
                    <CopyIcon data-icon="inline-start" />
                    Copy credential
                </ActionButton>
            </div>
            <p class="text-xs text-muted-foreground">
                Expires {timestamp(credential.expires_at)}. Can submit up to {credential.max_records}
                records (traces and outcomes) for {credential.capture.project} /
                {credential.capture.workflow}.
            </p>
        </div>
        <ConnectionSteps record={credential} />
    </div>
{/if}
