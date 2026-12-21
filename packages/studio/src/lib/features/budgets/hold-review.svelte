<script lang="ts">
    import { onMount } from "svelte";
    import { SvelteURLSearchParams } from "svelte/reactivity";
    import { Button } from "#lib/components/ui/button/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { openInferenceRequest } from "#lib/features/inference/open.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { budgetMoney, timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { Summary } from "./budget.ts";

    import {
        awsBillingEntries,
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

    async function copy(command: string) {
        try {
            await copyText(studio, command, "Billing command copied");
        } catch {
            studio.notify(
                "Open the review steps and select the command to copy it.",
            );
        }
    }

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
        const review = billing && compute && !!selected;
        const path = review ? "aws-billing" : source + "-holds";
        const outcome = status;
        const after = cursors.at(-1) ?? 0;
        const params = new SvelteURLSearchParams({
            after: String(after),
            limit: "10",
            ...(selected ? { profile: selected } : {}),
            ...(name ? { project: name } : {}),
            ...(outcome ? { status: outcome } : {}),
        });
        const controller = new AbortController();
        const signal = controller.signal;
        loading = true;
        failed = false;
        void studio
            .api<Report>("/v1/workspace-budget/" + path + "?" + params, {
                signal,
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
                Each row is a reserved stage. A run can hold funds for both
                training and serving.
                {#if status === "needs_cleanup"}
                    Confirm shutdown before reviewing charges.
                {:else if status === "needs_evidence"}
                    Shutdown is confirmed. Check the final provider charge
                    before releasing funds.
                {:else}
                    Finished jobs stay reserved until charges are confirmed.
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
                {#if compute && profile && (billing || amounts.needs_evidence.count > 0)}
                    <div class="grid min-w-0 justify-items-start gap-2">
                        <Button
                            variant="outline"
                            size="sm"
                            aria-expanded={billing}
                            {disabled}
                            onclick={() => (billing = !billing)}
                        >
                            {billing ? "Hide AWS review" : "Check AWS billing"}
                        </Button>
                        {#if billing && !disabled}
                            {@const { entries, held } =
                                awsBillingEntries(report)}
                            <p role="status">
                                {entries.length} of {report.items.length} stages on
                                this page eligible · {budgetMoney(held)} reserved
                            </p>
                            {#if entries.length >= 2}
                                {@const command =
                                    "faraday managed aws-billing-batch " +
                                    entries.join(" ")}
                                <p class="text-xs text-muted-foreground">
                                    Prepare one private query on the operator
                                    host. Sending it to AWS may incur a fee.
                                    Holds stay in place.
                                </p>
                                <Button
                                    size="sm"
                                    variant="outline"
                                    onclick={() => copy(command)}
                                >
                                    Copy billing command
                                </Button>
                                <details class="max-w-full min-w-0 text-xs">
                                    <summary
                                        class="cursor-pointer py-1 font-medium"
                                    >
                                        Show command and review steps
                                    </summary>
                                    <code
                                        class="my-2 block rounded bg-muted p-2 break-all select-all"
                                    >
                                        {command}
                                    </code>
                                    <p class="text-muted-foreground">
                                        Save the output privately as <code>
                                            request.json
                                        </code>. Once the payer returns
                                        <code>response.json</code>, repeat with
                                        <code>
                                            --request request.json --response
                                            response.json
                                        </code>.
                                    </p>
                                </details>
                            {:else if entries.length === 1}
                                <p class="text-xs text-muted-foreground">
                                    Open the eligible run to check a single
                                    stage.
                                </p>
                            {/if}
                        {/if}
                    </div>
                {/if}
                <ul
                    class="grid min-w-0 divide-y"
                    aria-label={compute ? "Held stages" : "Held requests"}
                >
                    {#each report.items as item ("run_id" in item ? item.run_id + item.kind : item.request_id)}
                        {@const row = receipt(item)}
                        <li
                            class="flex flex-wrap items-center justify-between gap-2 py-2 [overflow-wrap:anywhere] tabular-nums"
                        >
                            <div class="min-w-0 flex-1 basis-44">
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
                                <p class="text-xs text-muted-foreground">
                                    {item.project} / {row.group}
                                    <span
                                        aria-hidden="true"
                                        class="max-sm:hidden"
                                    >
                                        ·
                                    </span>
                                    <time
                                        class="max-sm:block"
                                        datetime={row.time}
                                    >
                                        {timestamp(row.time)}
                                    </time>
                                </p>
                            </div>
                            <div class="text-right">
                                <p>{budgetMoney(item.held_usd)}</p>
                                <p
                                    class="text-xs text-muted-foreground capitalize"
                                >
                                    {label(item.status)}
                                </p>
                                {#if billing && "run_id" in item && item.billing_status}
                                    <p class="text-xs font-medium">
                                        {billingLabels[item.billing_status]}
                                    </p>
                                {/if}
                                {#if "review_required" in item && item.review_required}<p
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
                                : "No holds for this selection."}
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
