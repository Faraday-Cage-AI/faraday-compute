<script lang="ts">
    import { onDestroy } from "svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import {
        profileColumns,
        checkPlan,
        type ColumnPlan,
    } from "./column-plan.ts";
    import type { Mapping, ParsedUpload } from "./upload.ts";

    let {
        parsed,
        pairs,
        disabled,
        excluded,
        mask,
        apply,
    }: {
        parsed: ParsedUpload;
        pairs: boolean;
        disabled: boolean;
        excluded: ReadonlySet<number>;
        mask: boolean;
        apply: (next: Mapping, extras: string[]) => void;
    } = $props();
    const studio = useStudio();
    const columns = $derived(profileColumns(parsed));
    const endpoints = $derived(
        studio.endpoints.filter(
            (e) =>
                e.enabled &&
                e.digest &&
                !e.alias &&
                e.budget?.can_dispatch &&
                e.budget.digest &&
                e.credential_configured !== false &&
                e.funded_requests !== 0 &&
                (e.requests_remaining === undefined ||
                    e.requests_remaining > 0),
        ),
    );
    let model = $state("");
    let pending = $state(false);
    let issue = $state("");
    let suggestion = $state.raw<ReturnType<typeof checkPlan>>();
    const endpoint = $derived(endpoints.find((e) => e.config.name === model));
    let active = true;
    onDestroy(() => {
        active = false;
    });
    async function propose() {
        if (!endpoint || pending || disabled || !studio.requireConnection())
            return;
        const epoch = studio.epoch;
        const source = parsed;
        const id = crypto.randomUUID();
        const digest = endpoint.digest;
        pending = true;
        issue = "";
        suggestion = undefined;
        try {
            const result = await studio.api<ColumnPlan>(
                "/v1/data/column-plan",
                {
                    method: "POST",
                    timeoutMs: 90000,
                    body: JSON.stringify({
                        model,
                        request_id: id,
                        endpoint_digest: digest,
                        budget_digest: endpoint.budget?.digest,
                        columns,
                        approve_one_request: true,
                    }),
                },
            );
            if (
                !active ||
                !studio.connected ||
                epoch !== studio.epoch ||
                source !== parsed ||
                disabled
            )
                return;
            if (
                result.request_id !== id ||
                result.model_requests !== 1 ||
                endpoint?.digest !== digest
            )
                throw new Error(
                    "Check the selected model and request history.",
                );
            suggestion = checkPlan(parsed, result, pairs, excluded, mask);
        } catch (e) {
            if (active && studio.epoch === epoch)
                issue =
                    e instanceof Error
                        ? e.message
                        : "Check usage before retrying.";
        } finally {
            pending = false;
            if (studio.epoch === epoch) await studio.refreshWorkspace();
        }
    }
</script>

{#if columns.length >= 3 && (endpoints.length || suggestion || issue)}
    <details class="mt-3 border-t pt-3 text-sm">
        <summary class="cursor-pointer font-medium">
            Suggest columns with a model
        </summary>
        <p class="mt-2 text-xs break-words text-muted-foreground">
            Sends these headers and counts only. Rows stay in your browser.
        </p>
        <ul class="my-2 max-h-36 overflow-y-auto text-xs">
            {#each columns as c (c.name)}
                <li class="flex flex-wrap justify-between gap-x-2 py-0.5">
                    <span class="break-all">{c.name}</span>
                    <span class="text-muted-foreground">
                        {c.present} filled · {c.distinct} unique
                    </span>
                </li>
            {/each}
        </ul>
        <select
            class="mb-2 h-9 w-full rounded-md border bg-background px-2"
            aria-label="Column suggestion model"
            bind:value={model}
            disabled={disabled || pending}
            onchange={() => {
                suggestion = undefined;
                issue = "";
            }}
        >
            <option value="">Choose a model</option>
            {#each endpoints as e (e.config.name)}
                <option value={e.config.name}>{e.config.name}</option>
            {/each}
        </select>
        {#if endpoint && !suggestion}
            <p class="mb-2 text-xs text-muted-foreground">
                Budget hold of ${endpoint.budget?.config
                    .reserve_per_request_usd} for one request, even if no fields match.
            </p>
        {/if}
        {#if suggestion}
            <div class="space-y-1 text-xs">
                <p>
                    Input · {[
                        suggestion.mapping.prompt,
                        ...suggestion.extras,
                    ].join(", ")}
                </p>
                <p>Answer · {suggestion.mapping.answer}</p>
                {#if suggestion.mapping.rejected}<p>
                        Rejected · {suggestion.mapping.rejected}
                    </p>{/if}
                <p>Group · {suggestion.mapping.group}</p>
                <p class="font-medium">
                    {suggestion.kept} usable · {suggestion.skipped} excluded
                </p>
                <Button
                    size="sm"
                    {disabled}
                    onclick={() => {
                        if (suggestion)
                            apply(suggestion.mapping, suggestion.extras);
                        suggestion = undefined;
                    }}
                >
                    Use suggested fields
                </Button>
            </div>
        {:else}
            <Button
                size="sm"
                variant="outline"
                disabled={disabled || pending || !endpoint}
                onclick={propose}
            >
                {pending ? "Checking columns…" : "Suggest fields · 1 request"}
            </Button>
        {/if}
        {#if issue}<p role="alert" class="mt-1 text-xs text-destructive">
                {issue}
            </p>{/if}
    </details>
{/if}
