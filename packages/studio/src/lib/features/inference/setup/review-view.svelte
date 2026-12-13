<!--
    @component
    The review of a validated endpoint configuration before it is saved. Saving is an
    explicit step; a save whose outcome is unknown offers the same save again or a check,
    never a new setup.
-->
<script lang="ts">
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceSetups } from "../open.ts";
    import {
        checkSave,
        editChoices,
        reviewActions,
        saveSetup,
        setupState,
    } from "./setup.ts";
    import SetupSummary from "./setup-summary.svelte";

    // Every detail view receives the open detail; this one has nothing to read from it.
    // eslint-disable-next-line no-empty-pattern
    let {}: DetailViewProps = $props();

    const studio = useStudio();
    const pending = $derived(setupState(studio).setupSave);
    const actions = $derived(pending ? reviewActions(pending) : null);
</script>

{#if pending && actions}
    <div class="flex flex-col gap-4">
        {#if pending.notice}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Description class="whitespace-pre-line">
                    {pending.notice}
                </Alert.Description>
            </Alert.Root>
        {/if}
        <p class="text-sm">
            Save these choices to return to them later. Registration is a
            separate host step.
        </p>
        <SetupSummary config={pending.config} />
        <div class="flex flex-wrap gap-2">
            {#if actions.save}
                <ActionButton
                    disabled={pending.saving}
                    action={() => saveSetup(studio)}
                >
                    {actions.save}
                </ActionButton>
            {/if}
            {#if actions.check}
                <ActionButton
                    variant={actions.checkPrimary ? "default" : "outline"}
                    disabled={pending.saving}
                    action={() => checkSave(studio)}
                >
                    Check save
                </ActionButton>
            {:else if actions.editChoices}
                <ActionButton
                    variant="outline"
                    disabled={pending.saving}
                    action={() => editChoices(studio)}
                >
                    Edit choices
                </ActionButton>
            {/if}
        </div>
        <RawDetails value={pending.config} title="Configuration to save" />
    </div>
{:else}
    <div class="flex flex-col gap-3">
        <p class="text-sm text-muted-foreground">
            This review is no longer open. Saved choices are listed in saved
            setups.
        </p>
        <div>
            <ActionButton
                variant="outline"
                action={() => openInferenceSetups(studio)}
            >
                Saved setups
            </ActionButton>
        </div>
    </div>
{/if}
