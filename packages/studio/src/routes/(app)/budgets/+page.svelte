<script lang="ts">
    import { untrack } from "svelte";
    import { resolve } from "$app/paths";
    import RefreshIcon from "@lucide/svelte/icons/refresh-cw";
    import Panel from "#lib/components/studio/panel.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { budgetMoney } from "#lib/format/index.ts";
    import { dateLabel, type Summary } from "#lib/features/budgets/budget.ts";
    import { archiveSize } from "#lib/features/models/storage.ts";
    import { watchBudget } from "#lib/features/budgets/watch.ts";
    import Editor from "#lib/features/budgets/editor.svelte";

    const studio = useStudio();
    // Renewal replaces the workspace object. Only a change in access should
    // discard an editor for this connection.
    const workspaceRole = $derived(studio.workspace?.workspace_role);
    const admin = $derived(workspaceRole === "admin");
    let record = $state.raw<Summary>();
    let editing = $state(false);
    let error = $state(false);
    let loading = $state(false);
    let ticket = $state(0);
    let stale = $state(false);
    const showingBalance = $derived(!!record && !editing && !loading && !error);
    const kinds = {
        training: "Training",
        serving: "GPU serving",
        evaluation: "Saved model evaluations",
        inference: "Inference and evaluation requests",
    } as const;
    const usage = Object.keys(kinds) as (keyof typeof kinds)[];
    const segments = $derived(
        record
            ? [
                  {
                      name: "Recorded compute costs",
                      value: record.recorded_usd,
                      color: "bg-primary",
                  },
                  {
                      name: "Pending holds",
                      value: record.held_usd,
                      color: "bg-amber-500",
                  },
                  {
                      name: record.archive_usd_per_gib_month
                          ? "Fixed storage reserve"
                          : "Storage reserve",
                      value: record.storage_reserve_usd,
                      color: "bg-violet-500",
                  },
                  ...(record.archive_usd_per_gib_month
                      ? [
                            {
                                name: "Archive reserve",
                                value: record.archive_reserve_usd ?? "0",
                                color: "bg-sky-500",
                            },
                        ]
                      : []),
              ]
            : [],
    );
    const ceiling = $derived(
        Math.max(
            Number(record?.limit_usd ?? 0),
            segments.reduce((sum, s) => sum + Number(s.value), 0),
        ),
    );
    function setSummary(info: Summary) {
        stale = false;
        record = info;
        if (admin && studio.workspace) {
            studio.workspace.budget_notice_unavailable = false;
            const warnings = [info, ...info.projects]
                .filter((x) => x.status && x.status !== "ok")
                .sort(
                    (a, b) => Number(a.available_usd) - Number(b.available_usd),
                );
            const warning = warnings[0];
            studio.workspace.budget_alert =
                warning?.status && warning.status !== "ok"
                    ? {
                          status: warning.status,
                          available_usd: warning.available_usd ?? "0",
                          project:
                              "project" in warning ? warning.project : null,
                          next_reset: info.next_reset,
                          other_alerts: warnings.length - 1,
                      }
                    : undefined;
        }
    }
    async function refresh() {
        const id = ++ticket;
        const epoch = studio.epoch;
        error = false;
        loading = true;
        try {
            const info = await studio.api<Summary>(
                "/v1/workspace-budget?history=true",
            );
            if (id === ticket && epoch === studio.epoch) setSummary(info);
        } catch {
            if (id === ticket && epoch === studio.epoch) {
                error = true;
                record = undefined;
            }
        } finally {
            if (id === ticket) loading = false;
        }
    }
    $effect(() => {
        const connected = studio.connected;
        const epoch = studio.epoch;
        const role = workspaceRole;
        untrack(() => {
            editing = false;
            record = undefined;
            error = false;
            if (connected && role && epoch === studio.epoch) void refresh();
        });
        return () => {
            ticket++;
        };
    });
    // Keep the editor pinned to its reviewed version. A background read that
    // started before an edit or manual refresh can never replace their result.
    $effect(() => {
        const role = workspaceRole;
        if (!studio.connected || !role || !showingBalance) return;
        const epoch = studio.epoch;
        const workspace = studio.workspaceId;
        const id = ticket;
        return watchBudget(studio, "budget.summary", async (tick) => {
            const active = () =>
                tick.active &&
                showingBalance &&
                studio.epoch === epoch &&
                workspace === studio.workspaceId &&
                workspaceRole === role &&
                ticket === id;
            if (!active()) return;
            try {
                const updated = await studio.api<Summary>(
                    "/v1/workspace-budget?history=true",
                    { signal: tick.signal },
                );
                if (active()) setSummary(updated);
            } catch {
                if (!active()) return;
                stale = true;
                if (admin && studio.workspace)
                    studio.workspace.budget_notice_unavailable = true;
            }
        });
    });

    function saved(summary: Summary) {
        editing = false;
        setSummary(summary);
        studio.notify("Monthly budget saved.");
    }
</script>

{#snippet actions()}
    <Button
        variant="outline"
        disabled={loading || editing}
        onclick={() => refresh()}
    >
        <RefreshIcon data-icon="inline-start" />Refresh
    </Button>
    {#if admin && record}<Button
            disabled={loading || stale}
            onclick={() => (editing = true)}
        >
            {record.revision ? "Edit budget" : "Set monthly budget"}
        </Button>{/if}
{/snippet}

<div class="grid min-w-0 gap-5">
    <PageHeading title="Budgets" {actions} />
    {#if error}
        <p role="alert">
            Couldn’t load the monthly budget. Refresh to try again.
        </p>
    {:else if record}
        {@const b = record}
        {#if stale}
            <p role="alert" class="rounded-lg border bg-card p-3 text-sm">
                Showing the last known balance. Refresh to check for new
                spending.
            </p>
        {/if}
        <section
            class="grid min-w-0 gap-5 rounded-xl border bg-card p-5 shadow-xs sm:p-6"
            aria-label="Monthly budget"
        >
            <div class="flex flex-wrap items-start justify-between gap-3">
                <div class="min-w-0">
                    <h2 class="text-sm text-muted-foreground">
                        {b.revision
                            ? "Available this month"
                            : "Workspace limit"}
                    </h2>
                    <p
                        class="mt-2 text-3xl font-semibold tracking-tight break-words tabular-nums"
                    >
                        {b.revision
                            ? budgetMoney(b.available_usd)
                            : "No monthly limit"}
                        {#if b.revision}<span
                                class="text-base font-normal text-muted-foreground"
                            >
                                of {budgetMoney(b.limit_usd)}
                            </span>{/if}
                    </p>
                </div>
                <p class="text-sm text-muted-foreground">
                    {b.revision ? "Resets" : "Next month starts"}
                    {dateLabel(b.next_reset)} UTC
                </p>
            </div>
            {#if b.revision}
                <div
                    aria-hidden="true"
                    class="flex h-2.5 overflow-hidden rounded-full bg-muted"
                >
                    {#each segments as s (s.name)}
                        <div
                            class={s.color}
                            style:width={ceiling
                                ? (Number(s.value) / ceiling) * 100 + "%"
                                : "0%"}
                        ></div>
                    {/each}
                </div>
            {/if}
            <dl
                class={[
                    "grid gap-3 tabular-nums",
                    b.archive_usd_per_gib_month
                        ? "sm:grid-cols-2 lg:grid-cols-4"
                        : "sm:grid-cols-3",
                ]}
            >
                {#each segments as s (s.name)}
                    <div
                        class="flex flex-wrap items-center justify-between gap-1 sm:grid"
                    >
                        <dt
                            class="flex items-center gap-2 text-sm text-muted-foreground"
                        >
                            <span class={["size-2 rounded-full", s.color]}
                            ></span>{s.name}
                        </dt>
                        <dd
                            class="text-lg font-medium [overflow-wrap:anywhere]"
                        >
                            {budgetMoney(s.value)}
                        </dd>
                    </div>
                {/each}
            </dl>
            {#if b.status === "exhausted"}
                <p
                    role="status"
                    class="rounded-lg bg-muted p-3 text-sm font-medium"
                >
                    New paid work is blocked.{Number(b.over_limit_usd) > 0
                        ? " Current commitments exceed the limit by " +
                          budgetMoney(b.over_limit_usd) +
                          "."
                        : ""}
                    {admin
                        ? "Review existing holds or edit the budget."
                        : "Ask a workspace admin to review the limit."}
                </p>
            {:else if b.status === "near"}
                <p role="status" class="text-sm font-medium">
                    At least 80% of the monthly limit is committed.
                </p>
            {/if}
            <p class="text-sm text-muted-foreground">
                {#if !b.revision}{admin
                        ? "Set one cap for training, serving and evaluations."
                        : "A workspace admin can set a monthly limit."}
                {/if}Compute and endpoint limits still apply. Outstanding holds
                carry over until reconciled.
            </p>
        </section>
        <Panel title="Activity since {dateLabel(b.period_start)}">
            <div
                class="grid grid-cols-2 gap-x-3 gap-y-1 text-sm tabular-nums sm:grid-cols-[2fr_1fr_1fr] sm:gap-y-4"
            >
                <span class="hidden text-muted-foreground sm:block">Usage</span>
                <span class="hidden text-right text-muted-foreground sm:block">
                    Recorded
                </span>
                <span class="hidden text-right text-muted-foreground sm:block">
                    Held
                </span>
                {#each usage as k (k)}
                    <span class="col-span-2 mt-2 sm:col-span-1 sm:mt-0">
                        {kinds[k]}
                    </span>
                    <span class="[overflow-wrap:anywhere] sm:text-right">
                        <span
                            class="block text-xs text-muted-foreground sm:hidden"
                        >
                            Recorded
                        </span>
                        {budgetMoney(b.usage[k]?.recorded_usd ?? "0")}
                    </span>
                    <span class="text-right [overflow-wrap:anywhere]">
                        <span
                            class="block text-xs text-muted-foreground sm:hidden"
                        >
                            Held
                        </span>
                        {budgetMoney(b.usage[k]?.held_usd ?? "0")}
                    </span>
                {/each}
            </div>
            {#if b.archive_accounting_unavailable}
                <p class="mt-5 text-sm text-muted-foreground">
                    Archive sizes are unavailable. Only the fixed storage
                    reserve applies.
                </p>
            {:else if b.archive_usd_per_gib_month || b.archive_bytes}
                <div class="mt-5 grid gap-1 border-t pt-4 text-sm">
                    <div
                        class="flex flex-wrap justify-between gap-2 font-medium"
                    >
                        <span>Model archives</span>
                        <span>{archiveSize(b.archive_bytes ?? 0)}</span>
                    </div>
                    <p class="text-muted-foreground">
                        {archiveSize(
                            (b.archive_bytes ?? 0) -
                                (b.archive_pending_bytes ?? 0),
                        )} published · {archiveSize(
                            b.archive_pending_bytes ?? 0,
                        )} pending
                        {#if b.archive_usd_per_gib_month}
                            · ${b.archive_usd_per_gib_month} per GiB-month
                        {:else}· No rate set{/if}
                    </p>
                    <p class="text-xs text-muted-foreground">
                        {#if b.archive_usd_per_gib_month}
                            This estimate uses published sizes and pending size
                            limits. Provider invoices may differ.
                        {:else if admin}
                            Set an archive rate in the budget to reserve storage
                            automatically.
                        {/if}
                    </p>
                </div>
            {/if}
        </Panel>
        {#if b.projects.length}
            <Panel title="Project limits" count={b.projects.length}>
                <ul class="grid divide-y">
                    {#each b.projects as p (p.project)}
                        <li
                            class="flex flex-wrap items-center justify-between gap-2 py-3 first:pt-0 last:pb-0"
                        >
                            <div class="min-w-0">
                                <p class="font-medium break-words">
                                    {p.project}
                                </p>
                                <p class="text-sm text-muted-foreground">
                                    {budgetMoney(p.recorded_usd)} recorded · {budgetMoney(
                                        p.held_usd,
                                    )} held
                                    {#if p.archive_reserve_usd}
                                        · {budgetMoney(p.archive_reserve_usd)} for
                                        archives
                                    {/if}
                                </p>
                            </div>
                            <p
                                class="min-w-0 text-sm [overflow-wrap:anywhere] tabular-nums"
                            >
                                {#if p.status === "exhausted"}
                                    {budgetMoney(p.limit_usd)} limit reached
                                    <span class="block font-medium">
                                        New paid work is blocked for this
                                        project.
                                    </span>
                                {:else}
                                    {budgetMoney(p.available_usd)} left of {budgetMoney(
                                        p.limit_usd,
                                    )}
                                    {#if p.status === "near"}
                                        <span class="block font-medium">
                                            At least 80% committed
                                        </span>
                                    {/if}
                                {/if}
                            </p>
                        </li>
                    {/each}
                </ul>
            </Panel>
        {/if}
        <p class="text-sm text-muted-foreground">
            {#if admin}
                Customer invoices and payment methods are in <a
                    class="text-primary underline"
                    href={resolve("/(app)/billing")}
                >
                    Billing
                </a>.
            {/if}
            For per-request holds and shared endpoint allowances, open
            <a
                class="text-primary underline"
                href={resolve("/(app)/inference")}
            >
                Inference
            </a> and choose Manage → Budgets.
        </p>
        {#if admin && b.history?.length}
            <details class="rounded-lg border bg-card px-4 py-3 text-sm">
                <summary class="cursor-pointer font-medium">
                    Budget history
                </summary>
                <ol class="mt-2 divide-y">
                    {#each b.history as version (version.revision)}
                        <li class="grid gap-1 py-3 break-words">
                            <strong>
                                Revision {version.revision} · {budgetMoney(
                                    version.policy.limit_usd,
                                )} monthly
                            </strong>
                            <span>
                                {version.actor} · {new Date(
                                    version.changed_at,
                                ).toLocaleString()}
                            </span>
                            <span class="text-muted-foreground">
                                Reset day {version.policy.reset_day} · {budgetMoney(
                                    version.policy.storage_reserve_usd,
                                )} for storage
                                {#if version.policy.archive_usd_per_gib_month}
                                    · Archives at ${version.policy
                                        .archive_usd_per_gib_month} per GiB-month
                                {/if}
                            </span>
                            {#each version.policy.projects as p (p.project)}
                                <span>
                                    {p.project} · {budgetMoney(p.limit_usd)}
                                </span>
                            {/each}
                        </li>
                    {/each}
                </ol>
            </details>
        {/if}
        {#if editing && admin}
            <Editor initial={b} done={saved} cancel={() => (editing = false)} />
        {/if}
    {:else}
        <p role="status" class="text-sm text-muted-foreground">
            Loading budget…
        </p>
    {/if}
</div>
