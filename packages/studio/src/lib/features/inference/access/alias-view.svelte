<!--
    @component
    One model name: its current target and version, with switching, history, pausing and
    a way to use it in the playground.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onMount, untrack } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceAliases } from "../open.ts";
    import type { InferenceAlias } from "../types.ts";
    import {
        aliasStatus,
        aliasTone,
        currentAlias,
        editInferenceAlias,
        openAliasHistory,
        takeConfirmedAlias,
        toggleInferenceAlias,
        useInferenceAlias,
    } from "./aliases.ts";
    import Disclosure from "./disclosure.svelte";
    import ReleasePanel from "./release-panel.svelte";
    import TargetSummary from "./target-summary.svelte";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const epoch = studio.epoch;
    const name = untrack(() => detail.params?.name ?? "");

    let ready = $state(false);
    let error = $state("");

    const record = $derived.by(() => {
        const alias = currentAlias(studio);
        return ready && alias?.name === name ? alias : null;
    });
    const saving = $derived(studio.inference.aliasSaving);

    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    async function load() {
        const loaded = await studio.api<InferenceAlias>(
            `/v1/inference/aliases/${encodeURIComponent(name)}`,
        );
        if (!current()) return;
        studio.inference.aliasRecord = loaded;
        ready = true;
    }

    $effect(() => {
        const shown = record;
        if (shown)
            untrack(() =>
                studio.retitleDetail(
                    detail.key,
                    shown.name,
                    `Model name · Version ${shown.revision}`,
                ),
            );
    });

    onMount(() => {
        const confirmed = takeConfirmedAlias(studio, name);
        if (confirmed) {
            studio.inference.aliasRecord = confirmed;
            ready = true;
            return;
        }
        load().catch((reason: unknown) => {
            if (current())
                error =
                    reason instanceof Error ? reason.message : String(reason);
        });
    });
</script>

{#if error}
    <div class="flex flex-col gap-3">
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>This model name could not be loaded.</Alert.Title>
            <Alert.Description>{error}</Alert.Description>
        </Alert.Root>
        <div>
            <Button
                variant="outline"
                onclick={() => openInferenceAliases(studio)}
            >
                All model names
            </Button>
        </div>
    </div>
{:else if !record}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-4 w-1/3" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-24 w-full" />
    </div>
{:else}
    {@const alias = record}
    {@const target = alias.target}
    <div class="flex flex-col gap-4">
        <div>
            <StatusBadge status={aliasStatus(alias)} tone={aliasTone(alias)} />
        </div>
        <p class="text-sm break-all">
            <code>{alias.name}</code> →
            {#if alias.rollout && alias.rollout.percent > 0 && alias.rollout.percent < 100}
                <strong>
                    {100 - alias.rollout.percent}% {modelLabel(
                        alias.rollout.baseline.endpoint,
                    )} · {alias.rollout.percent}% {modelLabel(
                        alias.rollout.candidate.endpoint,
                    )}
                </strong>
            {:else}
                <strong>{modelLabel(alias.endpoint)}</strong>
            {/if}
        </p>
        {#if alias.blocker}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Title>{alias.blocker}</Alert.Title>
            </Alert.Root>
        {/if}
        <div class="flex flex-wrap gap-2">
            <ActionButton
                disabled={Boolean(alias.blocker) || saving}
                action={() => useInferenceAlias(studio, alias.name)}
            >
                Use model
            </ActionButton>
            <ActionButton
                variant="outline"
                disabled={saving || Boolean(alias.rollout)}
                action={() => editInferenceAlias(studio, alias)}
            >
                Switch target
            </ActionButton>
            <Button
                variant="outline"
                disabled={saving}
                onclick={() => openAliasHistory(studio, alias.name)}
            >
                History & rollback
            </Button>
            <Button
                variant="ghost"
                disabled={saving}
                onclick={() => toggleInferenceAlias(studio, alias)}
            >
                {alias.enabled ? "Pause name" : "Resume name"}
            </Button>
        </div>
        <p class="text-xs text-muted-foreground">
            Applications still need access to the target. Switching does not
            reset budgets or change requests already in flight.
        </p>
        {#if studio.workspaceId === "home" && studio.workspace?.workspace_role !== "viewer" && (alias.rollout || (alias.endpoint.startsWith("managed-") && target?.config.aws?.service === "sagemaker"))}
            <ReleasePanel {alias} {current} refreshAlias={load} />
        {/if}
        <div class="flex flex-col gap-1">
            {#if target}
                <Disclosure title="Target, budget & data permission">
                    <TargetSummary
                        config={target.config}
                        budget={target.budget}
                    />
                </Disclosure>
            {/if}
            <Disclosure title="Version details">
                <KeyValues
                    entries={[
                        ["Changed", timestamp(alias.at)],
                        ["By", alias.actor],
                        ["Reason", alias.reason],
                        ["Project", alias.project],
                    ]}
                />
                <CodeBlock
                    class="break-all whitespace-pre-wrap"
                    code={alias.digest ?? ""}
                />
            </Disclosure>
        </div>
        <div class="flex flex-wrap gap-2">
            <ActionButton variant="outline" action={load}>Refresh</ActionButton>
            <Button
                variant="ghost"
                onclick={() => openInferenceAliases(studio)}
            >
                All model names
            </Button>
        </div>
    </div>
{/if}
