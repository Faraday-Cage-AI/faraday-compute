<!--
    @component
    A model name change awaiting review: the new target, its budget and data permission.
    Nothing is sent until the person applies it.
-->
<script lang="ts">
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceAlias, openInferenceAliases } from "../open.ts";
    import { pendingAliasChange, saveInferenceAlias } from "./aliases.ts";
    import CaptureDetails from "./capture-details.svelte";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));

    const draft = $derived.by(() => {
        const pending = pendingAliasChange(studio);
        return pending?.name === detail.params?.name ? pending : null;
    });
    const saving = $derived(studio.inference.aliasSaving);
</script>

{#if !draft}
    <div class="flex flex-col gap-3">
        <Alert.Root>
            <TriangleAlertIcon />
            <Alert.Title>
                This change is no longer pending. Open the current version.
            </Alert.Title>
        </Alert.Root>
        <div class="flex flex-wrap gap-2">
            <Button
                onclick={() =>
                    openInferenceAlias(studio, detail.params?.name ?? "")}
            >
                Check current version
            </Button>
            <Button
                variant="ghost"
                onclick={() => openInferenceAliases(studio)}
            >
                All model names
            </Button>
        </div>
    </div>
{:else}
    {@const config = draft.target.config}
    {@const budget = draft.target.budget}
    <div class="flex flex-col gap-4">
        <p class="text-sm break-all">
            {draft.current
                ? `${modelLabel(draft.current.endpoint)} → `
                : "Target: "}<strong>{modelLabel(config.name)}</strong>
        </p>
        <KeyValues
            entries={[
                ["Model", modelLabel(config.model)],
                ["Revision", config.model_revision],
                ["Destination", config.base_url],
                ["Data permission", config.data_policy_ref],
                [
                    "Budget",
                    `${budget?.config.name ?? ""} · ${budgetMoney(budget?.available_usd)} available`,
                ],
                ["Reason", String(draft.body.reason ?? "")],
            ]}
        />
        <CaptureDetails {config} />
        <p class="text-xs text-muted-foreground">
            Future requests use this target. Existing requests keep their target
            and charges. Applications need an explicit grant for this endpoint.
        </p>
        {#if draft.current && !draft.current.enabled}
            <p class="text-sm">This name will stay paused.</p>
        {/if}
        <div class="flex flex-wrap gap-2">
            <ActionButton
                disabled={saving}
                action={() => saveInferenceAlias(studio)}
            >
                {saving ? "Saving…" : "Apply change"}
            </ActionButton>
            <Button
                variant="ghost"
                disabled={saving}
                onclick={() => openInferenceAliases(studio)}
            >
                Cancel
            </Button>
        </div>
    </div>
{/if}
