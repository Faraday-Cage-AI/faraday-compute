<script lang="ts">
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { displayAccount } from "../training/customer-compute.ts";
    import { matchesWorkspace } from "./budget.ts";
    import { budgetMoney } from "#lib/format/index.ts";
    import { managedMicros } from "#lib/features/training/managed.ts";
    import { archiveSize } from "#lib/features/models/storage.ts";
    import { refreshInference } from "#lib/features/inference/state.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        amountPattern,
        archiveMicros,
        checkDraft,
        dateLabel,
        projectBalance,
        warningLabel,
        type Preview,
        remaining,
        type Summary,
        type Policy,
    } from "./budget.ts";
    import { onDestroy, untrack } from "svelte";
    import { ApiError } from "#lib/api/errors.ts";
    import {
        compareBudget,
        editableBudget,
        type Difference,
    } from "./confirmation.ts";
    import BudgetConflict from "./budget-conflict.svelte";
    import BalanceTarget from "./balance-target.svelte";
    import RetainedStorage from "./retained-storage.svelte";

    let {
        initial,
        addProject,
        done,
        cancel,
    }: {
        initial: Summary;
        addProject?: string;
        done: (summary: Summary, verified: boolean) => void;
        cancel: (refresh: boolean) => void;
    } = $props();
    const studio = useStudio();
    const seed = untrack(() => initial);
    let original = $state.raw(seed);
    const requested = untrack(() => addProject);
    const listId = $props.id();
    const firstDraft = editableBudget(seed);
    if (
        requested &&
        seed.projects.length < 32 &&
        !seed.projects.some((p) => p.project === requested)
    )
        firstDraft.projects.push({ project: requested, limit_usd: "" });
    let draft = $state<Policy>(firstDraft);
    const choices = $derived(
        (original.project_usage ?? []).map((p) => p.project).sort(),
    );
    // A missing rate preserves compatibility with older workspaces. Clearing a
    // previously saved rate is an explicit opt-out.
    const suggestion = $derived(original.suggested_archive_usd_per_gib_month);
    let rate = $state(seed.archive_usd_per_gib_month ?? "");
    const policy = $derived({
        ...draft,
        archive_usd_per_gib_month:
            rate || (original.archive_usd_per_gib_month ? null : undefined),
    });
    let sending = $state(false);
    let calculating = $state(false);
    let error = $state("");
    const invalid = $derived(checkDraft(policy));
    const workspace = untrack(() => studio.epoch);
    let preview = $state.raw<Preview>();
    let previewError = $state("");
    const period = $derived(
        draft.reset_day === original.reset_day
            ? original
            : preview?.reset_day === draft.reset_day
              ? preview
              : undefined,
    );
    const left = $derived(
        invalid || !period ? null : remaining(period, policy),
    );

    // A first cap can include charges from last month or exclude earlier
    // charges this month. Ask the ledger which entries the chosen dates cover.
    $effect(() => {
        const day = draft.reset_day;
        preview = undefined;
        previewError = "";
        if (
            day === original.reset_day ||
            !Number.isInteger(day) ||
            day < 1 ||
            day > 31
        )
            return;
        const controller = new AbortController();
        const { signal } = controller;
        untrack(async () => {
            try {
                const next = await studio.api<Preview>(
                    "/v1/workspace-budget/preview?reset_day=" +
                        day +
                        (original.project_usage
                            ? "&include_projects=true"
                            : ""),
                    { signal },
                );
                if (signal.aborted || workspace !== studio.epoch) return;
                if (
                    next.revision !== original.revision ||
                    next.reset_day !== day ||
                    (original.project_usage && !next.project_usage)
                ) {
                    error =
                        "This budget changed. Close and refresh Budgets before saving.";
                    return;
                }
                if (
                    next.archive_accounting_unavailable &&
                    !original.archive_accounting_unavailable
                ) {
                    previewError =
                        "Archive sizes changed. Reopen Budgets to check this period.";
                    return;
                }
                preview = next;
            } catch {
                if (!signal.aborted)
                    previewError =
                        "Couldn’t check this reset day. Choose another day or reopen Budgets.";
            }
        });
        return () => controller.abort();
    });
    const workspaceId = untrack(() => studio.workspaceId);
    const lifetime = new AbortController();
    onDestroy(() => lifetime.abort());
    function active() {
        return (
            !lifetime.signal.aborted &&
            workspace === studio.epoch &&
            workspaceId === studio.workspaceId &&
            studio.connected &&
            studio.workspace?.workspace_role === "admin"
        );
    }

    let checking = $state(false);
    let conflict = $state.raw<{ saved: Summary; changes: Difference[] }>();
    let submitted = $state.raw<Policy>();
    let unchanged = $state(false);

    function sameProfile(summary: Summary) {
        return (
            matchesWorkspace(summary, workspaceId) &&
            summary.compute_profile?.profile_sha256 ===
                original.compute_profile?.profile_sha256
        );
    }

    function finish(summary: Summary, verified: boolean) {
        done(summary, verified);
        if (studio.endpoints.length || studio.inferenceAliases?.items.length)
            refreshInference(studio).catch(() => {});
    }

    // A dropped response can follow a committed transaction. Check the
    // current policy without ever repeating the write on the admin's behalf.
    async function checkSaved() {
        if (!submitted || checking || !active()) return;
        checking = true;
        try {
            const latest = await studio.api<Summary>(
                "/v1/workspace-budget" +
                    (original.history ? "?history=true" : ""),
                { signal: lifetime.signal },
            );
            if (!active()) return;
            if (!sameProfile(latest)) {
                error =
                    "Compute account changed. Close and refresh to check the saved budget.";
                return;
            }
            if (latest.revision === original.revision) {
                unchanged = true;
                error = "No newer budget was found. Your draft is still here.";
                return;
            }
            const changes = compareBudget(original.revision, submitted, latest);
            if (changes.length) {
                conflict = { saved: latest, changes };
                return;
            }
            finish(latest, true);
        } catch {
            if (active())
                error =
                    "Couldn’t check the saved budget. Check again or close and refresh.";
        } finally {
            checking = false;
        }
    }

    function review(next: Policy) {
        if (!active() || !conflict) return;
        original = conflict.saved;
        draft = next;
        rate = next.archive_usd_per_gib_month ?? "";
        submitted = undefined;
        error = "";
        preview = undefined;
        conflict = undefined;
    }

    function closeEditor() {
        if (!sending && !checking)
            cancel(
                Boolean(
                    error || submitted || original.revision !== seed.revision,
                ),
            );
    }

    async function save(event: SubmitEvent) {
        event.preventDefault();
        if (
            sending ||
            checking ||
            calculating ||
            invalid ||
            !period ||
            error ||
            !active()
        )
            return;
        const change = $state.snapshot(policy);
        submitted = change;
        sending = true;
        try {
            const updated = await studio.post<Summary>("/v1/workspace-budget", {
                ...change,
                expected_revision: original.revision,
                expected_profile_sha256:
                    original.compute_profile?.profile_sha256,
            });
            if (!active()) return;
            if (
                sameProfile(updated) &&
                !compareBudget(original.revision, change, updated).length
            ) {
                finish(updated, false);
                return;
            }
        } catch (cause) {
            if (!active()) return;
            if (
                cause instanceof ApiError &&
                (cause.status === 401 || cause.status === 403)
            ) {
                submitted = undefined;
                error =
                    "Check your workspace access before editing this budget.";
                return;
            }
        } finally {
            sending = false;
        }
        await checkSaved();
    }
</script>

<Dialog.Root
    open
    onOpenChange={(open) => {
        if (!open) closeEditor();
    }}
>
    {#if conflict}
        <BudgetConflict {...conflict} {review} close={closeEditor} />
    {:else}
        {@render fields()}
    {/if}
</Dialog.Root>

{#snippet fields()}
    <Dialog.Content
        class="max-h-[90dvh] scroll-pb-36 overflow-y-auto pb-0 sm:max-w-lg"
        showCloseButton={!sending && !checking}
        escapeKeydownBehavior={sending || checking ? "ignore" : "close"}
        interactOutsideBehavior={sending || checking ? "ignore" : "close"}
    >
        <Dialog.Header>
            <Dialog.Title>
                {original.revision
                    ? "Edit monthly budget"
                    : "Set monthly budget"}
            </Dialog.Title>
            <Dialog.Description>
                {#if original.compute_profile?.customer_compute}
                    <span class="block font-medium text-foreground">
                        {displayAccount(
                            original.compute_profile.customer_compute,
                        )}
                    </span>
                {/if}
                Applies to this workspace. Existing charges and holds stay in place.
            </Dialog.Description>
        </Dialog.Header>
        <form onsubmit={save}>
            <fieldset
                class="grid min-w-0 gap-5"
                disabled={sending || checking || Boolean(error)}
            >
                <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <label class="grid gap-2 font-medium">
                        Monthly limit (USD)
                        <Input
                            required
                            inputmode="decimal"
                            pattern={amountPattern}
                            maxlength={17}
                            placeholder="100.00"
                            bind:value={draft.limit_usd}
                        />
                    </label>
                    <label class="grid gap-2 font-medium">
                        Reset day (UTC)
                        <Input
                            type="number"
                            required
                            min={1}
                            max={31}
                            step={1}
                            bind:value={draft.reset_day}
                        />
                    </label>
                </div>
                <p class="-mt-3 text-xs text-muted-foreground">
                    Short months use the last day. A limit of $0 stops new paid
                    work.
                </p>
                <div class="-mt-2 grid min-w-0 gap-2">
                    {#if period}
                        <p
                            class="text-sm [overflow-wrap:anywhere] tabular-nums"
                        >
                            {budgetMoney(period.recorded_usd)} recorded · {budgetMoney(
                                period.held_usd,
                            )} on hold
                        </p>
                    {/if}
                    {#if calculating}
                        <BalanceTarget
                            {period}
                            {policy}
                            profile={original.compute_profile}
                            close={(value) => {
                                if (value !== undefined)
                                    draft.limit_usd = value;
                                calculating = false;
                            }}
                        />
                    {:else}
                        <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            class="justify-self-start"
                            onclick={() => (calculating = true)}
                        >
                            Calculate limit
                        </Button>
                    {/if}
                </div>
                <div>
                    <label class="grid gap-2 font-medium">
                        Monthly storage reserve (USD)
                        <Input
                            required
                            inputmode="decimal"
                            pattern={amountPattern}
                            maxlength={17}
                            bind:value={draft.storage_reserve_usd}
                        />
                    </label>
                    <p class="mt-1.5 text-xs text-muted-foreground">
                        Fixed amount for uploads and other storage. Model
                        archives can be added separately.
                    </p>
                    {#key original.revision}
                        <RetainedStorage
                            reserve={draft.storage_reserve_usd}
                            {active}
                            onuse={(amount) =>
                                (draft.storage_reserve_usd = amount)}
                        />
                    {/key}
                </div>
                {#if original.archive_accounting_unavailable}
                    <p class="text-sm text-muted-foreground">
                        Archive sizes are unavailable. Ask the operator to check
                        the managed runs.
                    </p>
                {:else if original.archive_bytes !== undefined}
                    <div>
                        <label class="grid gap-2 font-medium">
                            Archive rate (USD per GiB-month)
                            <Input
                                inputmode="decimal"
                                maxlength={13}
                                placeholder="Optional"
                                bind:value={rate}
                            />
                        </label>
                        {#if suggestion && Number(suggestion) > 0 && rate !== suggestion}
                            <Button
                                type="button"
                                variant="link"
                                size="sm"
                                class="px-0"
                                onclick={() => (rate = suggestion)}
                            >
                                Use the Models rate of ${suggestion}
                            </Button>
                        {/if}
                        <p class="mt-1.5 text-xs text-muted-foreground">
                            {#if !rate && original.archive_usd_per_gib_month}
                                Saving will turn off the automatic archive
                                reserve.
                            {:else}
                                Enter a rate to reserve a full month for each
                                SageMaker serving archive. New training uses the
                                size limit until publication.
                            {/if}
                        </p>
                    </div>
                {/if}
                <div class="grid gap-2">
                    <div
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        <h3 class="font-medium">Project limits</h3>
                        <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={draft.projects.length >= 32}
                            onclick={() =>
                                draft.projects.push({
                                    project: "",
                                    limit_usd: "",
                                })}
                        >
                            Add project
                        </Button>
                    </div>
                    <p class="text-xs text-muted-foreground">
                        Use the project name on the compute profile or inference
                        budget. Projects without a limit share the workspace
                        balance.
                    </p>
                    {#if choices.length}
                        <datalist id={listId}>
                            {#each choices as choice (choice)}<option
                                    value={choice}
                                ></option>{/each}
                        </datalist>
                    {/if}
                    {#each draft.projects as project, i (project)}
                        <div
                            class="grid grid-cols-[minmax(0,1fr)_minmax(0,.8fr)_auto] items-center gap-1"
                        >
                            <Input
                                required
                                maxlength={63}
                                placeholder="Project"
                                list={choices.length ? listId : undefined}
                                aria-label={"Project name " + (i + 1)}
                                bind:value={project.project}
                            />
                            <Input
                                inputmode="decimal"
                                required
                                pattern={amountPattern}
                                maxlength={17}
                                placeholder="USD"
                                aria-label={"Project limit in USD " + (i + 1)}
                                bind:value={project.limit_usd}
                            />
                            <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                aria-label={"Remove project " + (i + 1)}
                                onclick={() => draft.projects.splice(i, 1)}
                            >
                                Remove
                            </Button>
                        </div>
                        {#if period && left !== null}
                            {@const estimate = projectBalance(
                                period,
                                project,
                                rate,
                                left,
                            )}
                            {#if estimate}
                                <div
                                    class="text-xs [overflow-wrap:anywhere] text-muted-foreground"
                                    aria-live="polite"
                                >
                                    {budgetMoney(
                                        Number(estimate.committed) / 1000000,
                                    )} committed ·
                                    {#if estimate.available === 0n}
                                        <strong class="text-foreground">
                                            Paid work blocked for {project.project}.
                                        </strong>
                                    {:else}
                                        {budgetMoney(
                                            Number(estimate.available) /
                                                1000000,
                                        )} available to {project.project}
                                    {/if}
                                    {#if estimate.shared}
                                        (workspace limit){/if}
                                    {#if estimate.available > 0n}
                                        <p>
                                            {warningLabel(
                                                project.limit_usd,
                                                estimate.left,
                                            )}
                                        </p>
                                    {/if}
                                </div>
                            {/if}
                        {/if}
                    {/each}
                </div>
                <div class="rounded-lg bg-muted p-3" aria-live="polite">
                    {#if !invalid && !period}
                        {#if previewError}<p role="alert">
                                {previewError}
                            </p>{:else if !error}Checking this period…{/if}
                    {:else if left !== null && period}
                        <p class="mb-1 text-xs text-muted-foreground">
                            From {dateLabel(period.period_start)} · Resets {dateLabel(
                                period.next_reset,
                            )} UTC
                        </p>
                        {#if rate}
                            <div
                                class="mb-2 flex flex-wrap justify-between gap-1"
                            >
                                Archives · {archiveSize(
                                    period.archive_bytes ?? 0,
                                )}
                                <span>
                                    {budgetMoney(
                                        Number(
                                            archiveMicros(
                                                period.archive_bytes ?? 0,
                                                rate,
                                            ),
                                        ) / 1000000,
                                    )}
                                </span>
                            </div>
                        {/if}
                        {#if left > 0n && original.compute_profile && left > managedMicros(original.compute_profile.available_usd)}
                            {@const profile = original.compute_profile}
                            <p class="mt-2 text-sm [overflow-wrap:anywhere]">
                                {"The compute allowance for " +
                                    profile.project +
                                    (Number(profile.available_usd) === 0
                                        ? " is exhausted."
                                        : " has " +
                                          budgetMoney(profile.available_usd) +
                                          " left.") +
                                    " Only your operator can raise it."}
                            </p>
                        {/if}
                    {:else if !draft.limit_usd}
                        Enter a monthly limit to check the balance.
                    {:else}
                        {invalid}
                    {/if}
                </div>
            </fieldset>
            <div
                class="bottom-0 mt-4 border-t bg-popover pt-3 pb-4 [@media(min-height:480px)]:sticky"
            >
                {#if calculating}
                    <p class="mb-3 text-xs text-muted-foreground">
                        Choose a calculated limit or close the calculator before
                        saving.
                    </p>
                {:else if left !== null && !error && !checking}
                    <div
                        class="mb-3 [overflow-wrap:anywhere]"
                        aria-live="polite"
                    >
                        {#if left <= 0n}
                            <strong>New paid work will be blocked.</strong>
                            {#if left < 0n}
                                <p class="mt-1 text-xs text-muted-foreground">
                                    Existing commitments exceed this limit by {budgetMoney(
                                        Number(-left) / 1000000,
                                    )}.
                                </p>
                            {/if}
                        {:else}
                            <div class="flex flex-wrap justify-between gap-1">
                                Estimated available after saving <strong>
                                    {budgetMoney(Number(left) / 1000000)}
                                </strong>
                            </div>
                            <p class="mt-1 text-xs text-muted-foreground">
                                {warningLabel(draft.limit_usd, left)}
                            </p>
                        {/if}
                    </div>
                {/if}
                {#if error && !checking}
                    <p role="alert" class="mb-2 text-sm text-destructive">
                        {error}
                    </p>
                {/if}
                <Dialog.Footer class="grid grid-cols-2 sm:flex">
                    <Button
                        type="button"
                        variant="outline"
                        disabled={sending || checking}
                        onclick={closeEditor}
                    >
                        Cancel
                    </Button>
                    {#if checking}
                        <Button type="button" disabled>Checking…</Button>
                    {:else if unchanged}
                        <Button
                            type="button"
                            onclick={() => {
                                unchanged = false;
                                submitted = undefined;
                                error = "";
                            }}
                        >
                            Keep editing
                        </Button>
                    {:else if error && submitted}
                        <Button type="button" onclick={checkSaved}>
                            Check again
                        </Button>
                    {:else}
                        <Button
                            type="submit"
                            disabled={sending ||
                                calculating ||
                                !!error ||
                                !!invalid ||
                                !period}
                        >
                            {sending ? "Saving…" : "Save budget"}
                        </Button>
                    {/if}
                </Dialog.Footer>
            </div>
        </form>
    </Dialog.Content>
{/snippet}
