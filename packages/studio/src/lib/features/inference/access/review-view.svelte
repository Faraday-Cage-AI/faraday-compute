<!--
    @component
    Access awaiting review: who may call which destinations, with what limits. Creating
    access sends no model request.
-->
<script lang="ts">
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceApplications } from "../open.ts";
    import { issueInferenceAccess } from "./access.ts";
    import GrantDestination from "./grant-destination.svelte";
    import type { GrantPreview } from "./types.ts";

    const studio = useStudio();

    // Every detail view receives the open detail; this one has nothing to read from it.
    // eslint-disable-next-line no-empty-pattern
    let {}: DetailViewProps = $props();

    const preview = $derived.by(() => {
        const selected = studio.selected as GrantPreview | null;
        return selected?.type === "inference-access-preview" ? selected : null;
    });
</script>

{#if !preview}
    <div class="flex flex-col gap-3">
        <Alert.Root>
            <TriangleAlertIcon />
            <Alert.Title>
                This review is no longer open. Start again from model access.
            </Alert.Title>
        </Alert.Root>
        <div>
            <Button
                variant="outline"
                onclick={() => openInferenceApplications(studio)}
            >
                Back to applications
            </Button>
        </div>
    </div>
{:else}
    {@const values = preview.body}
    <div class="flex flex-col gap-4">
        <p class="text-sm break-all">
            <strong>
                {String(preview.member ? values.member_email : values.name)}
            </strong>
            may send requests to the models below for project
            <strong>{String(values.project)}</strong>.
        </p>
        <KeyValues
            entries={[
                ["Application allowance", budgetMoney(values.max_usd)],
                ["Request limit", String(values.max_requests)],
                [
                    "Rate / concurrency",
                    `${values.requests_per_minute} per minute / ${values.max_concurrency} in flight`,
                ],
                [
                    "Input / output limits",
                    `${values.max_input_chars} characters / ${values.max_output_tokens} tokens`,
                ],
                ["Expires after", `${values.expires_in_hours} hours`],
                ["Approval", String(values.approval_ref)],
            ]}
        />
        <div class="grid gap-3 sm:grid-cols-2">
            {#each preview.endpoints as endpoint (endpoint.config.name)}
                <GrantDestination {endpoint} />
            {/each}
        </div>
        <p class="text-xs text-muted-foreground">
            The credential cannot change these destinations, recording policies
            or shared budgets. Failed or unknown requests retain their holds
            until an operator reviews them. Creating access sends no model
            request.
        </p>
        <div class="flex flex-wrap gap-2">
            <ActionButton
                disabled={Boolean(preview.issuing)}
                action={() => issueInferenceAccess(studio)}
            >
                {preview.member ? "Grant chat access" : "Create credential"}
            </ActionButton>
            <Button
                variant="outline"
                onclick={() => openInferenceApplications(studio)}
            >
                Cancel
            </Button>
        </div>
    </div>
{/if}
