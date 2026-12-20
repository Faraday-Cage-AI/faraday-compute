<script lang="ts">
    import { SvelteURLSearchParams } from "svelte/reactivity";
    import { Button } from "#lib/components/ui/button/index.js";
    import { openInferenceRequest } from "#lib/features/inference/open.ts";
    import { managedMicros } from "#lib/features/training/managed.ts";
    import { budgetMoney, short, timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { Summary } from "./budget.ts";

    const statuses = ["completed", "pending", "failed", "unknown"] as const;
    type Outcome = (typeof statuses)[number];
    type Balance = { count: number; held_usd: string };
    type Report = {
        total: Balance;
        by_status: Record<Outcome, Balance>;
        project: string | null;
        status: Outcome | null;
        next_after: number | null;
        items: {
            project: string;
            request_id: string;
            endpoint: string;
            budget: string;
            started_at: string;
            held_usd: string;
            review_required: boolean;
            status: Outcome;
        }[];
    };
    let {
        summary,
        refresh,
        disabled,
    }: {
        summary: Summary;
        refresh: () => Promise<void>;
        disabled: boolean;
    } = $props();
    const studio = useStudio();
    let open = $state(false);
    let project = $state("");
    let status = $state<Outcome | "">("");
    let cursors = $state<number[]>([0]);
    let report = $state.raw<Report>();
    let loading = $state(false);
    let failed = $state(false);

    const projects = $derived(
        (summary.project_usage ?? []).filter(
            (row) => Number(row.usage.inference?.held_usd) > 0,
        ),
    );
    const selected = $derived(projects.find((p) => p.project === project));
    const expected = $derived(
        project
            ? (selected?.usage.inference?.held_usd ?? "0")
            : summary.usage.inference?.held_usd,
    );
    const changed = $derived(
        report &&
            expected !== undefined &&
            managedMicros(report.total.held_usd) !== managedMicros(expected),
    );

    function filter(next: Outcome | "" = "") {
        status = next;
        cursors = [0];
    }

    $effect(() => {
        // Match the same workspace and project after each background budget refresh.
        if (!open || !summary || !studio.connected) {
            report = undefined;
            return;
        }
        const name = project;
        const outcome = status;
        const after = cursors.at(-1) ?? 0;
        const params = new SvelteURLSearchParams({
            after: String(after),
            limit: "10",
            ...(name ? { project: name } : {}),
            ...(outcome ? { status: outcome } : {}),
        });
        const controller = new AbortController();
        const signal = controller.signal;
        loading = true;
        failed = false;
        void studio
            .api<Report>("/v1/workspace-budget/request-holds?" + params, {
                signal,
            })
            .then((data) => {
                if (signal.aborted) return;
                if (
                    data.project !== (name || null) ||
                    data.status !== (outcome || null) ||
                    !data.total ||
                    !Number.isSafeInteger(data.total.count) ||
                    !data.by_status ||
                    statuses.reduce(
                        (n, k) => n + managedMicros(data.by_status[k].held_usd),
                        0n,
                    ) !== managedMicros(data.total.held_usd) ||
                    statuses.reduce(
                        (n, k) => n + data.by_status[k].count,
                        0,
                    ) !== data.total.count ||
                    !Array.isArray(data.items) ||
                    data.items.length > 10 ||
                    data.items.some(
                        (row) =>
                            !statuses.includes(row.status) ||
                            (name && row.project !== name) ||
                            (outcome && row.status !== outcome),
                    ) ||
                    (data.next_after !== null &&
                        (!Number.isSafeInteger(data.next_after) ||
                            data.next_after <= after))
                ) {
                    throw new Error();
                }
                report = data;
            })
            .catch(() => {
                if (!signal.aborted) failed = true;
            })
            .finally(() => {
                if (!signal.aborted) loading = false;
            });
        return () => controller.abort();
    });
</script>

<section
    aria-label="Request holds"
    class="mt-4 grid min-w-0 gap-3 border-t pt-3 text-sm"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <Button
            size="sm"
            variant="outline"
            aria-expanded={open}
            disabled={!open && disabled}
            onclick={() => {
                open = !open;
                project = "";
                filter();
            }}
        >
            {open ? "Hide request holds" : "Review request holds"}
        </Button>
        {#if open}
            <select
                class="h-9 max-w-full min-w-0 truncate rounded-md border bg-background px-2 sm:max-w-sm"
                aria-label="Filter request holds by project"
                value={project}
                onchange={(e) => {
                    project = e.currentTarget.value;
                    filter();
                }}
            >
                <option value="">All projects</option>
                {#if project && !selected}<option value={project}>
                        {project}
                    </option>{/if}
                {#each projects as row (row.project)}
                    <option value={row.project}>{row.project}</option>
                {/each}
            </select>
        {/if}
    </div>
    {#if open}
        <p class="text-muted-foreground">
            Funds stay reserved until an operator confirms the provider charge,
            even for failed requests.
        </p>
        {#if loading && (!report || report.project !== (project || null))}
            <p role="status">Checking request holds…</p>
        {:else if failed || changed}
            <div
                role="alert"
                class="flex flex-wrap items-center justify-between gap-2"
            >
                {failed
                    ? "Couldn’t verify request holds."
                    : "Request holds changed since this budget loaded."}
                <Button
                    size="sm"
                    variant="outline"
                    {disabled}
                    onclick={() => {
                        filter();
                        void refresh();
                    }}
                >
                    Refresh balances
                </Button>
            </div>
        {:else if report}
            {@const amounts = report.by_status}
            <div
                class="grid grid-cols-2 gap-2 sm:grid-cols-5"
                role="group"
                aria-label="Filter by outcome"
            >
                {#each ["" as const, ...statuses] as kind (kind)}
                    {@const amount = kind ? amounts[kind] : report.total}
                    <button
                        type="button"
                        aria-pressed={status === kind}
                        class="grid min-w-0 gap-1 rounded-md border px-2 py-2 text-left tabular-nums hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring aria-pressed:border-primary aria-pressed:bg-primary/5 max-sm:first:col-span-2"
                        onclick={() => filter(kind)}
                    >
                        <span
                            class="text-xs [overflow-wrap:anywhere] capitalize"
                        >
                            {kind || "All"} · {amount.count.toLocaleString(
                                "en-US",
                            )}
                        </span>
                        <strong class="font-medium [overflow-wrap:anywhere]">
                            {budgetMoney(amount.held_usd)}
                        </strong>
                    </button>
                {/each}
            </div>
            {#if loading}
                <p role="status">Checking request holds…</p>
            {:else}
                <ul class="grid min-w-0 divide-y" aria-label="Held requests">
                    {#each report.items as item (item.request_id)}
                        <li
                            class="flex flex-wrap items-center justify-between gap-2 py-2 [overflow-wrap:anywhere] tabular-nums"
                        >
                            <div class="min-w-0 flex-1 basis-44">
                                <button
                                    class="text-left font-medium text-primary underline underline-offset-2"
                                    aria-label={item.endpoint +
                                        " · " +
                                        short(item.request_id) +
                                        " · Open request"}
                                    {disabled}
                                    onclick={() =>
                                        openInferenceRequest(
                                            studio,
                                            item.request_id,
                                        )}
                                >
                                    {item.endpoint} · {short(item.request_id)}
                                </button>
                                <p class="text-xs text-muted-foreground">
                                    {item.project} / {item.budget}
                                    <span
                                        aria-hidden="true"
                                        class="max-sm:hidden"
                                    >
                                        ·
                                    </span>
                                    <time
                                        class="max-sm:block"
                                        datetime={item.started_at}
                                    >
                                        {timestamp(item.started_at)}
                                    </time>
                                </p>
                            </div>
                            <div class="text-right">
                                <p>{budgetMoney(item.held_usd)}</p>
                                <p
                                    class="text-xs text-muted-foreground capitalize"
                                >
                                    {item.status}
                                </p>
                                {#if item.review_required}<p
                                        class="text-xs font-medium"
                                    >
                                        Over reserve
                                    </p>{/if}
                            </div>
                        </li>
                    {:else}
                        <li class="py-2 text-muted-foreground">
                            {cursors.length > 1
                                ? "No more holds on this page."
                                : "No holds for this outcome."}
                        </li>
                    {/each}
                </ul>
                {@const next = report.next_after}
                {#if next || cursors.length > 1}
                    <div class="flex items-center justify-between gap-2">
                        <Button
                            variant="outline"
                            size="sm"
                            disabled={cursors.length === 1}
                            onclick={() => cursors.pop()}
                        >
                            Previous holds
                        </Button>
                        <span>Page {cursors.length}</span>
                        <Button
                            variant="outline"
                            size="sm"
                            disabled={!next}
                            onclick={() => next && cursors.push(next)}
                        >
                            Next holds
                        </Button>
                    </div>
                {/if}
            {/if}
        {/if}
    {/if}
</section>
