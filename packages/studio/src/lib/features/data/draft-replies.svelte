<script lang="ts">
    import { onDestroy } from "svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import { usd } from "../chat/format.ts";
    import {
        capacity,
        modelId,
        checkedDraft,
        draftModels,
        type Draft,
        type Drafts,
        type DraftResult,
    } from "./reply-drafts.ts";
    import type { LabelRow } from "./upload-labels.ts";

    let {
        rows,
        profile,
        close,
    }: {
        rows: LabelRow[];
        profile: string | undefined;
        close: (result?: DraftResult) => void;
    } = $props();

    const studio = useStudio();
    const models = $derived(draftModels(studio.endpoints));
    let choice = $state("");
    const endpoint = $derived(models.find((e) => modelId(e) === choice));
    const limit = $derived(
        endpoint ? Math.min(rows.length, capacity(endpoint)) : 0,
    );
    let selected = $state<number[]>([]);
    const requests = $derived(rows.filter((row) => selected.includes(row.row)));
    let sending = $state(false);
    let stop = $state(false);
    let sent = $state(0);
    let live = true;
    onDestroy(() => {
        live = false;
    });

    async function generate() {
        const target = endpoint;
        if (
            !target?.budget ||
            sending ||
            !requests.length ||
            requests.length > limit ||
            !studio.requireConnection()
        )
            return;
        const pin = profile;
        const workspace = studio.workspaceId;
        const epoch = studio.epoch;
        const current = () =>
            live &&
            studio.connected &&
            studio.epoch === epoch &&
            studio.workspaceId === workspace &&
            profile === pin;
        const approved = requests;
        const drafts: Drafts = {};
        const model = target.config.name;
        let notice = "";
        sending = true;
        try {
            for (const row of approved) {
                if (!current()) break;
                if (stop) {
                    notice =
                        "Stopped. The remaining requests stayed in this tab.";
                    break;
                }
                if (!endpoint || modelId(endpoint) !== modelId(target)) {
                    notice =
                        "The model or budget changed. Review the remaining requests.";
                    break;
                }
                const id = crypto.randomUUID();
                sent++;
                try {
                    const result = await studio.api<
                        Draft & { model_requests: number }
                    >("/v1/data/reply-drafts", {
                        method: "POST",
                        timeoutMs: 150000,
                        headers: pin
                            ? { "X-Faraday-Profile-SHA256": pin }
                            : undefined,
                        body: JSON.stringify({
                            model,
                            request_id: id,
                            prompt: row.prompt,
                            endpoint_digest: target.digest,
                            budget_digest: target.budget.digest,
                            approve_one_request: true,
                        }),
                    });
                    if (!current()) break;
                    drafts[row.row] = checkedDraft(row, model, id, result);
                } catch {
                    notice = `Row ${row.row} has no usable drafts. Check usage before retrying. Request ${id}.`;
                    break;
                }
            }
        } finally {
            if (current()) {
                close({ drafts, notice });
                void studio.refreshWorkspace();
            } else if (live) close();
        }
    }
</script>

<div class="min-w-0 space-y-3" aria-label="Draft replies" role="region">
    {#if sending}
        <p role="status">
            Drafting replies for request {sent} of {requests.length}…
        </p>
        <Button variant="outline" disabled={stop} onclick={() => (stop = true)}>
            {stop ? "Stopping after this request" : "Stop after this request"}
        </Button>
    {:else}
        <label class="block font-medium">
            Draft with
            <select
                class="mt-1 block w-full rounded-md border bg-background p-2"
                bind:value={choice}
                onchange={() => (selected = [])}
            >
                <option value="">Choose a model</option>
                {#each models as e (modelId(e))}
                    <option value={modelId(e)}>
                        {e.config.name} · {e.config.model}
                    </option>
                {/each}
            </select>
        </label>
        {#if endpoint?.budget}
            {@const hold = Number(
                endpoint.budget.config.reserve_per_request_usd,
            )}
            <p class="text-xs break-words text-muted-foreground">
                {endpoint.config.base_url} · {endpoint.config.data_policy_ref}
            </p>
            <fieldset class="min-w-0 space-y-2">
                <legend class="font-medium">
                    Choose requests to send · {requests.length} of {rows.length} selected
                </legend>
                <p class="text-xs text-muted-foreground">
                    Each checked prompt goes separately to this model for two
                    drafts. This includes any context you added. Group IDs stay
                    in your browser.
                </p>
                {#if limit > 1}
                    <Button
                        size="sm"
                        variant="outline"
                        onclick={() =>
                            (selected =
                                selected.length === limit
                                    ? []
                                    : rows.slice(0, limit).map((r) => r.row))}
                    >
                        {selected.length === limit
                            ? "Clear selection"
                            : "Select first " + limit}
                    </Button>
                {/if}
                <div class="divide-y rounded-lg border">
                    {#each rows as row (row.row)}
                        <label class="flex items-start gap-2 p-2">
                            <input
                                class="mt-1"
                                type="checkbox"
                                value={row.row}
                                bind:group={selected}
                                disabled={selected.length >= limit &&
                                    !selected.includes(row.row)}
                            />
                            <span
                                class="min-w-0 [overflow-wrap:anywhere] whitespace-pre-wrap"
                            >
                                <span class="mr-1 text-muted-foreground">
                                    Row {row.row} ·
                                </span>{row.prompt}
                            </span>
                        </label>
                    {/each}
                </div>
            </fieldset>
            {#if requests.length}
                <p class="text-xs text-muted-foreground">
                    Selected {requests.length === 1 ? "row" : "rows"}
                    {requests.map((r) => r.row).join(", ")}
                </p>
            {/if}
            <p class="text-sm break-words" role="status">
                {endpoint.budget.config.name} · {usd(hold)} per request · {usd(
                    hold * requests.length,
                )} total hold
            </p>
            <p class="text-xs text-muted-foreground">
                Charges can differ from the hold, even if you reject both
                drafts.
            </p>
        {:else if !models.length || choice}
            <p role="status">
                Check model access, remaining budget and trace settings.
            </p>
        {/if}
        <div class="flex flex-wrap gap-2">
            <Button
                disabled={!endpoint ||
                    !requests.length ||
                    requests.length > limit}
                onclick={generate}
            >
                {requests.length
                    ? "Approve and send " +
                      requests.length +
                      (requests.length === 1 ? " request" : " requests")
                    : "Approve and send"}
            </Button>
            <Button variant="outline" onclick={() => close()}>Cancel</Button>
        </div>
    {/if}
</div>
