<!--
    @component
    A just-issued application credential: its secret, shown this once, and how a service
    uses it. The secret stays in this view and is gone once it closes.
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
    import { budgetMoney, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceApplications } from "../open.ts";
    import {
        openInferenceApplication,
        takeIssuedGrant,
        withoutSecret,
    } from "./access.ts";
    import ApplicationSetup from "./application-setup.svelte";
    import type { InferenceGrant } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const uid = $props.id();

    let ready = $state(false);
    let record = $state<InferenceGrant | null>(null);
    let secret = $state("");
    let access = $state(false);

    onMount(() => {
        const issued = takeIssuedGrant(studio, detail.params?.id ?? "");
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
                    openInferenceApplication(studio, {
                        id: detail.params?.id ?? "",
                    })}
            >
                Manage
            </Button>
        </div>
    </div>
{:else}
    {@const grant = record}
    <div class="flex flex-col gap-5">
        <p class="text-sm">
            The secret is shown once. Store it before closing; the server keeps
            only its hash.
        </p>
        <div class="flex flex-col gap-2">
            <Label for="{uid}-secret">Inference credential</Label>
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
                Expires {timestamp(grant.expires_at)}. {grant.max_requests} requests,
                up to {budgetMoney(grant.max_usd)} in holds and recorded charges.
            </p>
        </div>
        <ApplicationSetup record={grant} bind:access />
        <div>
            <Button
                variant="outline"
                onclick={() => openInferenceApplications(studio)}
            >
                Back to applications
            </Button>
        </div>
    </div>
{/if}
