<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";

    interface Item {
        step: number;
        bytes: number;
        saved_at: string;
        review_sha256: string;
    }
    interface Page {
        run_id: string;
        max_steps: number;
        items: Item[];
        next_before: number | null;
    }
    interface Checked extends Item {
        run_id: string;
        remaining_steps: number;
        verified_at: string;
        compute_reserved: boolean;
    }

    let { id, current }: { id: string; current: () => boolean } = $props();
    const studio = useStudio();
    let busy = $state(false),
        issue = $state(""),
        expanded = $state(false);
    let page = $state.raw<Page | null>(null),
        verified = $state.raw<Checked | null>(null);
    let active = true;
    onDestroy(() => {
        active = false;
    });
    const ready = () => active && current();
    const link = () =>
        "/v1/managed-runs/" + encodeURIComponent(id) + "/training-steps";
    const choice = (row: Item) => ({
        step: row.step,
        review_sha256: row.review_sha256,
    });
    const size = (n: number) =>
        n < 1024
            ? n + " B"
            : n < 1024 * 1024
              ? Math.ceil(n / 1024) + " KB"
              : (n / (1024 * 1024)).toFixed(1) + " MB";

    async function list(before?: number | null) {
        if (!ready() || busy) return;
        busy = true;
        expanded = true;
        issue = "";
        verified = null;
        try {
            const value = await studio.api<Page>(
                link() + (before ? "?before=" + before : ""),
            );
            if (!ready()) return;
            let cursor = before ?? value.max_steps;
            if (
                value.run_id !== id ||
                !Number.isInteger(value.max_steps) ||
                value.max_steps < 1 ||
                value.max_steps > 10000 ||
                !Array.isArray(value.items) ||
                value.items.length > 25
            )
                throw new Error();
            for (const item of value.items) {
                if (
                    !Number.isInteger(item.step) ||
                    item.step < 1 ||
                    item.step >= cursor ||
                    !Number.isSafeInteger(item.bytes) ||
                    item.bytes <= 0 ||
                    !/^[a-f0-9]{64}$/.test(item.review_sha256) ||
                    !Number.isFinite(Date.parse(item.saved_at))
                )
                    throw new Error();
                cursor = item.step;
            }
            if (
                value.next_before !== null &&
                (value.next_before !== cursor || !value.items.length)
            )
                throw new Error();
            page = value;
        } catch {
            if (ready()) {
                page = null;
                issue =
                    "Couldn’t read the private saves. Check the source permissions and storage.";
            }
        } finally {
            busy = false;
        }
    }
    async function check(row: Item) {
        if (!ready() || busy || !page) return;
        busy = true;
        issue = "";
        verified = null;
        try {
            const checked = await studio.post<Checked>(
                link() + "/verify",
                choice(row),
            );
            if (!ready()) return;
            if (
                checked.run_id !== id ||
                checked.step !== row.step ||
                checked.review_sha256 !== row.review_sha256 ||
                checked.bytes !== row.bytes ||
                checked.remaining_steps !== page.max_steps - row.step ||
                checked.compute_reserved !== false ||
                !Number.isFinite(Date.parse(checked.verified_at))
            )
                throw new Error();
            verified = checked;
        } catch {
            if (ready())
                issue =
                    "Couldn’t verify this step. Refresh the saves and check the retained files.";
        } finally {
            busy = false;
        }
    }
    async function copy(row: Checked) {
        if (!ready() || busy || row !== verified) return;
        try {
            await copyText(
                studio,
                JSON.stringify({ run_id: id, verify_step: choice(row) }),
                "Training status arguments copied.",
            );
        } catch {
            if (ready())
                issue =
                    "Clipboard unavailable. Verify this step again from training_status.";
        }
    }
</script>

<section
    aria-label="Private training steps"
    class="grid gap-2 rounded-md border p-3 text-sm"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <strong>Saved training steps</strong>
        <Button
            size="sm"
            variant="outline"
            disabled={busy}
            aria-expanded={expanded}
            onclick={() => (expanded ? (expanded = false) : list())}
        >
            {expanded ? "Hide saves" : "View saves"}
        </Button>
    </div>
    {#if expanded}
        <p class="text-muted-foreground">
            Check the optimizer and training position for this run. Verification
            won’t start a worker.
        </p>
        {#if page}
            {#each page.items as row (row.step)}
                <div
                    class="flex flex-wrap items-center justify-between gap-2 border-t pt-2"
                >
                    <div>
                        Step {row.step} of {page.max_steps}
                        <div class="text-xs text-muted-foreground">
                            {timestamp(row.saved_at)} · {size(row.bytes)}
                        </div>
                    </div>
                    <Button
                        size="sm"
                        variant="outline"
                        disabled={busy}
                        aria-label={"Verify step " + row.step}
                        onclick={() => check(row)}
                    >
                        Verify
                    </Button>
                </div>
                {#if verified?.step === row.step}
                    {@const checked = verified}
                    <div
                        class="grid justify-items-start gap-1 rounded-md bg-muted p-3"
                        role="status"
                    >
                        <strong>
                            Step {checked.step} verified · {checked.remaining_steps}
                            steps left
                        </strong>
                        <span class="text-xs">
                            {timestamp(checked.verified_at)} · Resume requires an
                            operator.
                        </span>
                        <Button
                            variant="link"
                            size="sm"
                            onclick={() => copy(checked)}
                        >
                            Copy MCP arguments
                        </Button>
                    </div>
                {/if}
            {:else}<p>No complete saves yet.</p>{/each}
        {/if}
        {#if busy}<p role="status">Checking saved steps…</p>{/if}
        {#if issue}<p role="alert">{issue}</p>{/if}
        <div class="flex gap-2">
            <Button
                size="sm"
                variant="ghost"
                disabled={busy}
                onclick={() => list()}
            >
                Refresh saves
            </Button>
            {#if page?.next_before}<Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onclick={() => list(page?.next_before)}
                >
                    Older steps
                </Button>{/if}
        </div>
    {/if}
</section>
