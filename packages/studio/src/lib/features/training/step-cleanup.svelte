<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { archiveSize, estimate } from "#lib/features/models/storage.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        checkPreview,
        reasons,
        ruleFor,
        type Preview,
        type Save,
        type Storage,
    } from "./step-cleanup.ts";

    let {
        id,
        newest,
        maxSteps,
        total,
        rate,
        current,
    }: {
        id: string;
        newest: Save;
        maxSteps: number;
        total: Storage;
        rate: number | null;
        current: () => boolean;
    } = $props();
    const studio = useStudio();
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    let date = $state(""),
        latest = $state("1"),
        extra = $state("");
    let busy = $state(false),
        issue = $state("");
    let review = $state.raw<Preview | null>(null);
    const rule = $derived(ruleFor(date, latest, extra));

    function clear() {
        review = null;
        issue = "";
    }

    async function preview(before?: number | null) {
        if (!alive || !current() || !rule || busy) return;
        const offset =
            before && review
                ? review.offset +
                  (before === review.next_before ? review.items.length : 0)
                : 0;
        const request = {
            ...rule,
            ...(review ? { review_sha256: review.review_sha256 } : {}),
            ...(before ? { before_step: before } : {}),
        };
        clear();
        busy = true;
        try {
            const value = await studio.post<Preview>(
                "/v1/managed-runs/" +
                    encodeURIComponent(id) +
                    "/training-steps/cleanup-preview",
                request,
            );
            if (alive && current())
                review = checkPreview(
                    value,
                    request,
                    offset,
                    id,
                    total,
                    newest,
                    maxSteps,
                );
        } catch {
            if (alive && current())
                issue =
                    "Couldn’t verify this preview. Refresh saves and check the selected steps and access.";
        } finally {
            busy = false;
        }
    }

    async function copy() {
        if (!alive || !current() || !review || !rule || busy) return;
        const request = {
            ...rule,
            ...(review.request.before_step
                ? { before_step: review.request.before_step }
                : {}),
            review_sha256: review.review_sha256,
        };
        try {
            await copyText(
                studio,
                JSON.stringify({ run_id: id, preview_step_cleanup: request }),
                "Copied training_status arguments.",
            );
        } catch {
            if (alive && current())
                issue = "Clipboard unavailable. Try copying again.";
        }
    }
</script>

<details class="mt-3 min-w-0 border-t pt-3">
    <summary class="cursor-pointer font-medium">Preview cleanup</summary>
    <div class="mt-3 grid min-w-0 gap-3 text-xs">
        <p class="text-muted-foreground">
            Check what you could remove from this run. No saves are changed or
            deleted.
        </p>
        <div class="flex flex-wrap gap-2">
            <label class="grid gap-1">
                Saved before (UTC)
                <Input
                    type="date"
                    class="w-40"
                    bind:value={date}
                    disabled={busy}
                    oninput={clear}
                />
            </label>
            <label class="grid gap-1">
                Keep newest
                <Input
                    class="w-24"
                    inputmode="numeric"
                    maxlength={4}
                    bind:value={latest}
                    disabled={busy}
                    oninput={clear}
                />
            </label>
            <label class="grid min-w-32 flex-1 gap-1">
                Also keep steps
                <Input
                    placeholder="e.g. 3, 8"
                    maxlength={149}
                    bind:value={extra}
                    disabled={busy}
                    oninput={clear}
                />
            </label>
        </div>
        {#if date && !rule}
            <p role="alert">
                Keep at least one save. Enter up to 25 unique step numbers
                separated by commas.
            </p>
        {/if}
        <div class="flex flex-wrap items-center gap-2">
            <Button
                size="sm"
                variant="outline"
                disabled={!rule || busy}
                onclick={() => preview(review?.request.before_step)}
            >
                {review ? "Check again" : "Review saves"}
            </Button>
            {#if busy}<span role="status">Verifying the newest save…</span>{/if}
            {#if review}
                <Button size="sm" variant="ghost" onclick={copy}>
                    Copy preview for MCP
                </Button>
            {/if}
        </div>
        {#if issue}<p role="alert">{issue}</p>{/if}
        {#if review}
            {@const amount = review.eligible}
            <div
                class="grid gap-1 rounded-md bg-muted p-3 tabular-nums"
                role="status"
            >
                <strong class="text-sm">
                    {amount.count} of {total.count} eligible · {archiveSize(
                        amount.bytes,
                    )}
                </strong>
                <p>
                    {amount.bytes.toLocaleString("en-US")} bytes recorded{rate !==
                    null
                        ? " · " +
                          estimate(amount.bytes, rate) +
                          " per month at your rate"
                        : ""}
                </p>
                <p>
                    {total.count - amount.count} protected · Step {review
                        .verified_latest.step} verified · {review
                        .verified_latest.remaining_steps} steps left
                </p>
                {#if review.active}<p>
                        All saves stay protected until the run and its cleanup
                        finish.
                    </p>{/if}
            </div>
            {#if total.count > 25}
                <p class="text-muted-foreground">
                    Showing {review.offset + 1}–{review.offset +
                        review.items.length} of {total.count} saves
                </p>
            {/if}
            <div class="max-h-60 min-w-0 divide-y overflow-y-auto">
                {#each review.items as row (row.step)}
                    <details class="py-2">
                        <summary class="cursor-pointer tabular-nums">
                            <strong>Step {row.step}</strong> · {reasons[
                                row.reason
                            ]} · {archiveSize(row.bytes)}
                        </summary>
                        <p class="mt-1 text-muted-foreground">
                            {new Date(row.saved_at).toISOString().slice(0, 10)} UTC
                            · {row.bytes.toLocaleString("en-US")} bytes
                        </p>
                        <ul class="mt-1 font-mono break-all">
                            {#each row.files as file (file)}<li>
                                    {file}
                                </li>{/each}
                        </ul>
                    </details>
                {/each}
            </div>
            <div class="flex flex-wrap gap-2">
                {#if review.request.before_step}
                    <Button size="sm" variant="ghost" onclick={() => preview()}>
                        Newest saves
                    </Button>
                {/if}
                {#if review.next_before}
                    <Button
                        size="sm"
                        variant="ghost"
                        onclick={() => preview(review?.next_before)}
                    >
                        Older saves
                    </Button>
                {/if}
            </div>
        {/if}
    </div>
</details>
