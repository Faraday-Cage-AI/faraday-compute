<script lang="ts">
    import { onMount } from "svelte";
    import { ApiError } from "#lib/api/errors.ts";
    import { SvelteURLSearchParams } from "svelte/reactivity";
    import { Button } from "#lib/components/ui/button/index.js";
    import AwsChargeCommands from "#lib/features/budgets/aws-charge-commands.svelte";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { openInferenceRequest } from "#lib/features/inference/open.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { budgetMoney, timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { Summary } from "./budget.ts";

    import {
        awsBillingEntries,
        billingGroups,
        cancellationPreview,
        holdPageSize,
        billingLabels,
        label,
        receipt,
        matchesBudget,
        validateReport,
        statuses,
        type Ledger,
        type Report,
    } from "./hold-review.ts";

    let {
        ledger,
        reviewCurrent = false,
        summary,
        refresh,
        disabled,
    }: {
        ledger: Ledger;
        reviewCurrent?: boolean;
        summary: Summary;
        refresh: () => Promise<void>;
        disabled: boolean;
    } = $props();
    const studio = useStudio();
    let open = $state(false);
    const compute = $derived(ledger === "compute");
    const title = $derived(compute ? "Compute holds" : "Request holds");
    let scope = $state("");
    const profile = $derived(scope.startsWith("@") ? scope.slice(1) : "");
    const project = $derived(profile ? "" : scope);
    let status = $state("");
    let cursors = $state<number[]>([0]);
    let report = $state.raw<Report>();
    let loading = $state(false);
    let failed = $state(false);
    let billing = $state(false);

    const projects = $derived(
        (summary.project_usage ?? []).filter((row) =>
            compute
                ? Number(row.active_compute_held_usd) > 0 ||
                  Number(row.finished_compute_held_usd) > 0
                : Number(row.usage.inference?.held_usd) > 0,
        ),
    );
    const changed = $derived(report && !matchesBudget(summary, report, ledger));

    let section: HTMLElement;
    onMount(() => {
        const current = summary.compute_profile;
        if (
            !compute ||
            !reviewCurrent ||
            disabled ||
            !current ||
            !(Number(current.held_usd) > 0)
        )
            return;
        scope = "@" + current.name;
        open = true;
        section.focus({ preventScroll: true });
        section.scrollIntoView({ block: "start" });
    });

    async function copyPreview(command: string) {
        try {
            await copyText(
                studio,
                command,
                "Cancellation review command copied",
            );
        } catch {
            studio.notify("Select the command below to copy it.");
        }
    }

    function filter(next: string) {
        status = next;
        cursors = [0];
    }

    function resetReview() {
        billing = false;
        filter("");
    }

    $effect(() => {
        // Match the same workspace and project after each background budget refresh.
        if (!open || !summary || !studio.connected) {
            report = undefined;
            return;
        }
        const name = project;
        const selected = profile;
        const source = ledger;
        const review = billing && compute;
        const path = review ? "aws-billing" : source + "-holds";
        const outcome = status;
        const after = cursors.at(-1) ?? 0;
        const params = new SvelteURLSearchParams({
            after: String(after),
            limit: String(holdPageSize(review, selected)),
            ...(review && !selected ? { group_by_profile: "true" } : {}),
            ...(selected ? { profile: selected } : {}),
            ...(name ? { project: name } : {}),
            ...(outcome ? { status: outcome } : {}),
        });
        const controller = new AbortController();
        const signal = controller.signal;
        loading = true;
        failed = false;
        const base = "/v1/workspace-budget/" + path + "?" + params;
        const read = (url: string) => studio.api<Report>(url, { signal });
        void read(review ? base + "&review_stops=true" : base)
            .catch((error: unknown) => {
                // Older operators reject unknown fields and redact the field name.
                // Drop only the optional hints, retaining the exact scope and cursor.
                if (
                    review &&
                    !signal.aborted &&
                    error instanceof ApiError &&
                    error.status === 422 &&
                    error.fields.length === 1 &&
                    error.fields[0]?.type === "extra_forbidden"
                )
                    return read(base);
                throw error;
            })
            .then((data) => {
                if (signal.aborted) return;
                report = validateReport(
                    data,
                    source,
                    name,
                    selected,
                    outcome,
                    after,
                    review,
                );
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

{#snippet heldRows(items: Report["items"])}
    <ul
        class="grid min-w-0 divide-y"
        aria-label={compute ? "Held stages" : "Held requests"}
    >
        {#each items as item ("run_id" in item ? item.run_id + item.kind : item.request_id)}
            {@const row = receipt(item)}
            <li
                class="flex flex-wrap items-center justify-between gap-2 py-2 [overflow-wrap:anywhere] tabular-nums"
            >
                <div class="min-w-0 flex-1 basis-44">
                    {#if "run_id" in item && item.operator === "go"}
                        <p class="font-medium">{row.title}</p>
                        <p class="text-xs text-muted-foreground">
                            Review in the Go operator
                        </p>
                    {:else}
                        <button
                            class="text-left font-medium text-primary underline underline-offset-2"
                            aria-label={row.title + " · " + row.action}
                            {disabled}
                            onclick={() =>
                                "run_id" in item
                                    ? openManagedRun(
                                          studio,
                                          { id: item.run_id },
                                          "charges",
                                      )
                                    : openInferenceRequest(
                                          studio,
                                          item.request_id,
                                      )}
                        >
                            {row.title}
                        </button>
                    {/if}
                    <p class="text-xs text-muted-foreground">
                        {#if !billing || profile}
                            {item.project} / {row.group}
                            <span aria-hidden="true" class="max-sm:hidden">
                                ·
                            </span>
                        {/if}
                        <time class="max-sm:block" datetime={row.time}>
                            {timestamp(row.time)}
                        </time>
                    </p>
                </div>
                <div class="sm:text-right">
                    <p>{budgetMoney(item.held_usd)}</p>
                    {#if !billing || item.status !== "needs_evidence"}
                        <p class="text-xs text-muted-foreground capitalize">
                            {label(item.status)}
                        </p>
                    {/if}
                    {#if billing && "run_id" in item && item.billing_status}
                        <p class="text-xs font-medium">
                            {#if item.receipt_check === "before_dispatch"}
                                Stopped before dispatch
                            {:else if item.receipt_check === "missing_training_meter"}
                                No training meter saved
                            {:else}
                                {billingLabels[item.billing_status]}
                            {/if}
                        </p>
                    {/if}
                    {#if "review_required" in item && item.review_required}<p
                            class="text-xs font-medium"
                        >
                            Over reserve
                        </p>{/if}
                </div>
                {#if billing && !disabled && "run_id" in item && item.receipt_check}
                    {@const command = cancellationPreview(item)}
                    {#if command}
                        <details
                            class="min-w-0 basis-full rounded-md bg-muted px-3 py-2 text-xs"
                        >
                            <summary class="cursor-pointer font-medium">
                                Review this reservation
                            </summary>
                            <p class="my-2 text-muted-foreground">
                                Run this on the operator host. The hold stays
                                until an operator verifies the provider records.
                            </p>
                            <code class="mb-2 block break-all select-all">
                                {command}
                            </code>
                            <Button
                                size="sm"
                                variant="outline"
                                onclick={() => copyPreview(command)}
                            >
                                Copy cancellation review
                            </Button>
                        </details>
                    {:else}
                        <p class="basis-full text-xs text-muted-foreground">
                            Open the run and select “Verify AWS training usage”
                            to check the job. Its charge is still unknown.
                        </p>
                    {/if}
                {/if}
            </li>
        {:else}
            <li class="py-2 text-muted-foreground">
                {cursors.length > 1
                    ? "No more holds on this page."
                    : "No holds for this selection."}
            </li>
        {/each}
    </ul>
{/snippet}

<section
    aria-label={title}
    bind:this={section}
    tabindex="-1"
    class="mt-4 grid min-w-0 scroll-mt-20 gap-3 border-t pt-3 text-sm"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <Button
            size="sm"
            variant="outline"
            aria-expanded={open}
            disabled={!open && disabled}
            onclick={() => {
                open = !open;
                scope = "";
                resetReview();
            }}
        >
            {open ? "Hide" : "Review"}
            {ledger} holds
        </Button>
        {#if open}
            <select
                class="h-9 max-w-full min-w-0 truncate rounded-md border bg-background px-2 sm:max-w-sm"
                aria-label={compute
                    ? "Filter compute holds by project or profile"
                    : "Filter request holds by project"}
                value={scope}
                onchange={(e) => {
                    scope = e.currentTarget.value;
                    resetReview();
                }}
            >
                <option value="">All projects</option>
                {#if compute && summary.compute_profile}
                    <option value={"@" + summary.compute_profile.name}>
                        Current profile · {summary.compute_profile.name}
                    </option>
                {/if}
                {#if profile && summary.compute_profile?.name !== profile}
                    <option value={scope}>{profile}</option>
                {/if}
                {#if project && !projects.some((p) => p.project === project)}<option
                        value={scope}
                    >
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
            {#if compute}
                {#if status === "needs_cleanup"}
                    Confirm shutdown before reviewing charges.
                {:else if billing || status === "needs_evidence"}
                    Verify the final provider charge before releasing any funds.
                {:else}
                    Training and serving have separate holds. Funds stay
                    reserved until charges are confirmed.
                {/if}
            {:else}
                Funds stay reserved until an operator confirms the provider
                charge, even for failed requests.
            {/if}
        </p>
        {#if loading && (!report || report.project !== (project || null) || (report.profile ?? null) !== (profile || null))}
            <p role="status">Checking {ledger} holds…</p>
        {:else if failed || changed}
            <div
                role="alert"
                class="flex flex-wrap items-center justify-between gap-2"
            >
                {failed
                    ? "Couldn’t verify " + ledger + " holds."
                    : title + " changed since this budget loaded."}
                {#if billing}
                    <Button variant="outline" size="sm" onclick={resetReview}>
                        Back to holds
                    </Button>
                {/if}
                <Button
                    size="sm"
                    variant="outline"
                    {disabled}
                    onclick={() => {
                        resetReview();
                        void refresh();
                    }}
                >
                    Refresh balances
                </Button>
            </div>
        {:else if report}
            {@const amounts = report.by_status}
            <div
                class={[
                    "grid grid-cols-2 gap-2",
                    compute ? "sm:grid-cols-4" : "sm:grid-cols-5",
                ]}
                role="group"
                aria-label={compute
                    ? "Filter by review status"
                    : "Filter by outcome"}
            >
                {#each ["", ...statuses[ledger]] as kind (kind)}
                    {@const amount = kind ? amounts[kind] : report.total}
                    <button
                        type="button"
                        aria-pressed={status === kind}
                        class={[
                            "grid min-w-0 gap-1 rounded-md border px-2 py-2 text-left tabular-nums hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring aria-pressed:border-primary aria-pressed:bg-primary/5",
                            !compute && "max-sm:first:col-span-2",
                        ]}
                        onclick={() => filter(kind)}
                    >
                        <span
                            class="text-xs [overflow-wrap:anywhere] capitalize"
                        >
                            {label(kind)} · {amount.count.toLocaleString(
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
                <p role="status">Checking {ledger} holds…</p>
            {:else}
                {#if compute && (billing || amounts.needs_evidence.count > 0)}
                    <div class="grid min-w-0 justify-items-start gap-2">
                        <Button
                            variant="outline"
                            size="sm"
                            aria-expanded={billing}
                            {disabled}
                            onclick={() => {
                                billing = !billing;
                                if (!profile) cursors = [0];
                            }}
                        >
                            {billing
                                ? "Hide AWS review"
                                : profile
                                  ? "Check AWS billing"
                                  : "Review AWS by profile"}
                        </Button>
                        {#if billing && profile && !disabled}
                            {@const { entries, held } = awsBillingEntries(
                                report.items,
                            )}
                            <p role="status">
                                {#if entries.length}
                                    {entries.length} of {report.items.length} stages
                                    on this page eligible · {budgetMoney(held)} reserved
                                {:else if report.items.length}
                                    No stages on this page are ready for an AWS
                                    query. Holds remain in place.
                                {/if}
                            </p>
                            {#if entries.length}
                                <AwsChargeCommands {entries} />
                            {/if}
                        {/if}
                    </div>
                {/if}
                {#if billing && !profile && !disabled && report.items.length}
                    {@const groups = billingGroups(report)}
                    {@const eligible = groups.reduce(
                        (n, g) => n + g.entries.length,
                        0,
                    )}
                    <div class="grid min-w-0 gap-2">
                        <p role="status" class="text-sm">
                            {#if eligible}
                                <strong class="font-medium tabular-nums">
                                    {eligible} of
                                    {report.items.length} stages on this page eligible
                                </strong>
                                · {budgetMoney(
                                    groups.reduce((n, g) => n + g.held, 0),
                                )} reserved.
                                <span class="text-muted-foreground">
                                    Review each profile separately.
                                </span>
                            {:else}
                                No stages on this page are ready for an AWS
                                query. Holds remain in place.
                            {/if}
                        </p>
                        {#each groups as group (group.profile)}
                            <details
                                class="min-w-0 rounded-md border bg-background"
                                name="aws-profile"
                            >
                                <summary
                                    class="cursor-pointer rounded-md px-3 py-2 [overflow-wrap:anywhere] hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring"
                                >
                                    <span class="font-medium">
                                        {group.profile}
                                    </span>
                                    <span class="text-xs text-muted-foreground">
                                        · {group.project}
                                    </span>
                                    <span
                                        class="mt-0.5 block pl-4 text-xs tabular-nums sm:float-right"
                                    >
                                        {group.entries.length} of {group.rows
                                            .length} eligible
                                        {#if group.entries.length}
                                            · {budgetMoney(group.held)} reserved
                                        {:else if group.rows.every((r) => !r.receipt_check && r.billing_status === group.rows[0].billing_status)}
                                            · {billingLabels[
                                                group.rows[0].billing_status!
                                            ]}
                                        {:else}
                                            · See individual stages
                                        {/if}
                                    </span>
                                </summary>
                                <div class="grid min-w-0 gap-2 border-t p-3">
                                    {#if group.entries.length}
                                        <AwsChargeCommands
                                            entries={group.entries}
                                        />
                                    {/if}
                                    {@render heldRows(group.rows)}
                                </div>
                            </details>
                        {/each}
                    </div>
                {:else}
                    {@render heldRows(report.items)}
                {/if}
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
