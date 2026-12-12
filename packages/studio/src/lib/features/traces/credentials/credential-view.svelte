<!--
    @component
    One application credential: its policy, use and expiry, with replacement, revocation
    and the steps that connect a service.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { TraceCredential } from "../types.ts";
    import ConnectionSteps from "./connection-steps.svelte";
    import { contentLabel, revocable } from "./logic.ts";
    import {
        openTraceCredential,
        replaceTraceCredential,
        revokeTraceCredential,
    } from "./open.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let record = $state<TraceCredential | null>(null);
    let error = $state("");

    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    async function load() {
        const loaded = await studio.api<TraceCredential>(
            `/v1/trace-credentials/${encodeURIComponent(id)}`,
        );
        if (!current()) return;
        record = loaded;
        studio.selected = { type: "trace-credential", id, record: loaded };
        studio.retitleDetail(detail.key, loaded.name || id);
    }

    async function reload() {
        if (studio.epoch !== epoch) return;
        if (studio.detail?.key === detail.key) await load();
        else if (record) openTraceCredential(studio, record);
    }

    onMount(() => {
        load().catch((reason: unknown) => {
            if (current())
                error =
                    reason instanceof Error ? reason.message : String(reason);
        });
    });
</script>

{#if error}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>This credential could not be loaded.</Alert.Title>
        <Alert.Description>{error}</Alert.Description>
    </Alert.Root>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-1/3" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const credential = record}
    {@const capture = credential.capture}
    <div class="flex flex-col gap-5">
        <div class="flex flex-wrap gap-2">
            <StatusBadge status={credential.status} />
            <StatusBadge status={capture.evidence_kind} />
        </div>
        <KeyValues
            entries={[
                ["Workflow", `${capture.project} / ${capture.workflow}`],
                ["Content", contentLabel(capture)],
                ["Expires", timestamp(credential.expires_at)],
                ["Captured", `${credential.used} / ${credential.max_records}`],
                [
                    "Last used",
                    credential.last_used_at
                        ? timestamp(credential.last_used_at)
                        : "Not used yet",
                ],
                ["Created by", credential.created_by],
            ]}
        />
        <div class="flex flex-wrap gap-2">
            <Button
                variant="outline"
                onclick={() => replaceTraceCredential(studio, credential)}
            >
                Create replacement
            </Button>
            {#if revocable(credential)}
                <Button
                    variant="ghost"
                    class="text-destructive"
                    onclick={() =>
                        revokeTraceCredential(studio, credential, reload)}
                >
                    Revoke credential
                </Button>
            {/if}
        </div>
        <p class="text-xs text-muted-foreground">
            Secrets cannot be retrieved. Create and test a replacement, update
            your service, then revoke the old credential. Revocation stops new
            captures; it does not delete existing records.
        </p>
        <ConnectionSteps record={credential} />
        <div class="flex flex-col gap-1">
            <RawDetails value={capture} title="Approved capture policy" />
            <RawDetails
                value={credential.events ?? []}
                title="Credential history"
            />
        </div>
    </div>
{/if}
