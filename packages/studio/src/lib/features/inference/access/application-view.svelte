<!--
    @component
    One grant. An application's credential shows its use, replacement, revocation and
    setup; a teammate's chat access shows how they sign in. Neither shows a secret.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onMount, untrack } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { budgetMoney, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceApplications } from "../open.ts";
    import {
        exampleOrigin,
        newInferenceApplication,
        revocable,
        revokeInferenceAccess,
    } from "./access.ts";
    import ApplicationSetup from "./application-setup.svelte";
    import type { InferenceGrant } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const epoch = studio.epoch;
    const id = untrack(() => detail.params?.id ?? "");

    let record = $state<InferenceGrant | null>(null);
    let error = $state("");
    let access = $state(false);

    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    async function load() {
        const loaded = await studio.api<InferenceGrant>(
            `/v1/inference/credentials/${encodeURIComponent(id)}`,
        );
        if (!current()) return;
        record = loaded;
        studio.selected = {
            type: loaded.member_email
                ? "inference-member"
                : "inference-credential",
            id,
            record: loaded,
        };
        if (loaded.member_email)
            studio.retitleDetail(
                detail.key,
                loaded.member_email,
                "Chat access",
            );
        else studio.retitleDetail(detail.key, loaded.name, "Inference access");
    }

    onMount(() => {
        load().catch((reason: unknown) => {
            if (current())
                error =
                    reason instanceof Error ? reason.message : String(reason);
        });
    });

    const models = (grant: InferenceGrant) =>
        grant.models.map((model) => modelLabel(model.endpoint)).join(", ");
</script>

{#if error}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This access could not be loaded.</Alert.Title>
        <Alert.Description>{error}</Alert.Description>
    </Alert.Root>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-1/3" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else if record.member_email}
    {@const grant = record}
    <div class="flex flex-col gap-4">
        <div><StatusBadge status={grant.status} /></div>
        <KeyValues
            entries={[
                ["Project", grant.project],
                ["Models", models(grant)],
                ["Requests", `${grant.used} / ${grant.max_requests}`],
                ["Available", budgetMoney(grant.available_usd)],
                ["Expires", timestamp(grant.expires_at)],
                ["Approval", grant.approval_ref],
            ]}
        />
        {#if grant.status === "active"}<p class="text-sm break-all">
                Use company sign-in at <code>
                    {exampleOrigin.current()}/studio/
                </code>. No email was sent.
            </p>{/if}
        <div class="flex flex-wrap gap-2">
            {#if revocable(grant)}
                <Button
                    variant="outline"
                    class="text-destructive"
                    onclick={() => revokeInferenceAccess(studio, grant.id)}
                >
                    Revoke access
                </Button>
            {/if}
            <Button
                variant="outline"
                onclick={() => openInferenceApplications(studio)}
            >
                Back to access
            </Button>
        </div>
        <div class="flex flex-col gap-1">
            <RawDetails
                value={grant.contracts ?? []}
                title="Destinations and recording"
            />
            <RawDetails value={grant.events ?? []} title="Access history" />
        </div>
    </div>
{:else}
    {@const grant = record}
    <div class="flex flex-col gap-4">
        <div><StatusBadge status={grant.status} /></div>
        <KeyValues
            entries={[
                ["Project", grant.project],
                ["Models", models(grant)],
                ["Expires", timestamp(grant.expires_at)],
                ["Requests", `${grant.used} / ${grant.max_requests}`],
                ["Available allowance", budgetMoney(grant.available_usd)],
                [
                    "Held / recorded charges",
                    `${budgetMoney(grant.held_usd)} / ${budgetMoney(grant.recorded_charges_usd)}`,
                ],
                ["Approval", grant.approval_ref],
            ]}
        />
        <div class="flex flex-wrap gap-2">
            <Button
                variant="outline"
                onclick={() => newInferenceApplication(studio, grant)}
            >
                Create replacement
            </Button>
            {#if revocable(grant)}
                <Button
                    variant="ghost"
                    class="text-destructive"
                    onclick={() => revokeInferenceAccess(studio, grant.id)}
                >
                    Revoke access
                </Button>
            {/if}
            <Button
                variant="ghost"
                onclick={() => openInferenceApplications(studio)}
            >
                Back to applications
            </Button>
        </div>
        {#if revocable(grant)}
            <p class="text-xs text-muted-foreground">
                Verify the replacement before revoking access. In-flight
                requests can still finish and incur charges.
            </p>
        {/if}
        {#if grant.status === "active"}
            <ApplicationSetup record={grant} bind:access />
        {/if}
        <div class="flex flex-col gap-1">
            <RawDetails
                value={grant.contracts ?? []}
                title="Approved destinations and recording"
            />
            <RawDetails value={grant.events ?? []} title="Access history" />
        </div>
    </div>
{/if}
