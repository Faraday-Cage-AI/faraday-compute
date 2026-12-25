<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceRequest } from "../open.ts";
    import {
        checkLabel,
        checkUnresolved,
        type Release,
        type ShadowReceipt,
        type ShadowSubmission,
    } from "./releases.ts";

    const {
        record,
        submission,
        receipt,
        busy,
        onSeparate,
    }: {
        record?: Release;
        submission?: ShadowSubmission;
        receipt?: ShadowReceipt;
        busy: boolean;
        onSeparate: () => void;
    } = $props();
    const studio = useStudio();
    const recent = $derived(
        (record?.recent_shadow_checks ?? []).filter(
            (row) =>
                row.stage_id === record?.observed?.stage_id &&
                row.request_id !== submission?.id,
        ),
    );
    // A successful POST also identifies the request on older Studio servers.
    const result = $derived(
        receipt ??
            (typeof submission?.passed === "boolean"
                ? { status: "completed" as const, passed: submission.passed }
                : undefined),
    );
</script>

{#snippet details(id: string)}
    <code class="break-all">{id}</code>
    <button
        class="w-fit cursor-pointer font-medium text-primary underline-offset-4 hover:underline"
        type="button"
        disabled={busy}
        onclick={() => openInferenceRequest(studio, id)}
    >
        View request &amp; cost
    </button>
{/snippet}

{#if submission}
    <div
        class="flex min-w-0 flex-col gap-1 rounded-md border p-3 text-xs"
        role="status"
    >
        <strong class="text-sm">
            {record && record.observed?.stage_id !== submission.stageId
                ? "Earlier shadow check"
                : "Your shadow check"}
            · {result ? checkLabel(result) : busy ? "Checking…" : "Unconfirmed"}
        </strong>
        {#if result}
            {@render details(submission.id)}
        {:else}
            <code class="break-all">{submission.id}</code>
        {/if}
        {#if !busy && (!result || (result.status !== "pending" && checkUnresolved(result)))}
            {#if submission.error}<span class="break-words">
                    {submission.error}
                </span>{/if}
            <span>
                Refresh the release to check this ID. A new request could cost
                extra.
            </span>
            {#if record?.observed && record.observed.stage_id === submission.stageId && record.enabled}
                <Button variant="outline" size="sm" onclick={onSeparate}>
                    Prepare a separate check
                </Button>
            {/if}
        {:else if result?.status === "pending"}
            <span>
                Refresh the release to see the result. No need to resubmit.
            </span>
        {/if}
    </div>
{/if}

{#if recent.length}
    <details class="rounded-md border p-2 text-xs">
        <summary class="cursor-pointer">
            Recent shadow checks · {recent.length}
        </summary>
        {#each recent as item (item.request_id)}
            <div class="mt-2 flex min-w-0 flex-col gap-1 border-t pt-2">
                <span>
                    <strong>{checkLabel(item)}</strong> · {timestamp(
                        item.started_at,
                    )}
                </span>
                {@render details(item.request_id)}
            </div>
        {/each}
    </details>
{/if}
