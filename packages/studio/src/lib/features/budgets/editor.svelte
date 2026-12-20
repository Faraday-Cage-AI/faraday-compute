<script lang="ts">
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import { managedMicros } from "#lib/features/training/managed.ts";
    import { archiveSize } from "#lib/features/models/storage.ts";
    import { refreshInference } from "#lib/features/inference/state.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        amountPattern,
        archiveMicros,
        checkDraft,
        decimal,
        dateLabel,
        projectBalance,
        warningLabel,
        type Preview,
        remaining,
        type Summary,
        type Policy,
    } from "./budget.ts";
    import { untrack } from "svelte";

    let {
        initial,
        addProject,
        done,
        cancel,
    }: {
        initial: Summary;
        addProject?: string;
        done: (summary: Summary) => void;
        cancel: () => void;
    } = $props();
    const studio = useStudio();
    const original = untrack(() => initial);
    const requested = untrack(() => addProject);
    const listId = $props.id();
    let draft = $state<Policy>({
        limit_usd:
            original.limit_usd === undefined ? "" : decimal(original.limit_usd),
        reset_day: original.reset_day,
        storage_reserve_usd: decimal(original.storage_reserve_usd),
        archive_usd_per_gib_month:
            original.archive_usd_per_gib_month ?? undefined,
        projects: original.projects.map(({ project, limit_usd }) => ({
            project,
            limit_usd: decimal(limit_usd),
        })),
    });
    if (
        requested &&
        original.projects.length < 32 &&
        !original.projects.some((p) => p.project === requested)
    )
        draft.projects.push({ project: requested, limit_usd: "" });
    const choices = $derived(
        (original.project_usage ?? []).map((p) => p.project).sort(),
    );
    // A missing rate preserves compatibility with older workspaces. Clearing a
    // previously saved rate is an explicit opt-out.
    const suggestion = original.suggested_archive_usd_per_gib_month;
    let rate = $state(original.archive_usd_per_gib_month ?? "");
    const policy = $derived({
        ...draft,
        archive_usd_per_gib_month:
            rate || (original.archive_usd_per_gib_month ? null : undefined),
    });
    let sending = $state(false);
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
    async function save(event: SubmitEvent) {
        event.preventDefault();
        if (
            sending ||
            invalid ||
            !period ||
            error ||
            workspace !== studio.epoch ||
            studio.workspace?.workspace_role !== "admin"
        )
            return;
        sending = true;
        try {
            const updated = await studio.post<Summary>("/v1/workspace-budget", {
                ...policy,
                expected_revision: original.revision,
            });
            if (
                workspace !== studio.epoch ||
                studio.workspace?.workspace_role !== "admin"
            )
                return;
            if (updated.revision !== original.revision + 1) throw new Error();
            done(updated);
            if (
                studio.endpoints.length ||
                studio.inferenceAliases?.items.length
            )
                refreshInference(studio).catch(() => {});
        } catch {
            error =
                "Couldn’t confirm this change. Close and refresh Budgets to see the current limit before trying again.";
        } finally {
            sending = false;
        }
    }
</script>

<Dialog.Root
    open
    onOpenChange={(open) => {
        if (!open && !sending) cancel();
    }}
>
    <Dialog.Content
        class="max-h-[90dvh] scroll-pb-36 overflow-y-auto pb-0 sm:max-w-lg"
        showCloseButton={!sending}
        escapeKeydownBehavior={sending ? "ignore" : "close"}
        interactOutsideBehavior={sending ? "ignore" : "close"}
    >
        <Dialog.Header>
            <Dialog.Title>
                {original.revision
                    ? "Edit monthly budget"
                    : "Set monthly budget"}
            </Dialog.Title>
            <Dialog.Description>
                Applies to this workspace. Existing charges and holds stay in
                place.
            </Dialog.Description>
        </Dialog.Header>
        <form onsubmit={save}>
            <fieldset
                class="grid min-w-0 gap-5"
                disabled={sending || Boolean(error)}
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
            {#if error}<p role="alert" class="mt-3 text-destructive">
                    {error}
                </p>{/if}
            <div
                class="bottom-0 mt-4 border-t bg-popover pt-3 pb-4 [@media(min-height:480px)]:sticky"
            >
                {#if left !== null && !error}
                    <div
                        class="mb-3 [overflow-wrap:anywhere]"
                        aria-live="polite"
                    >
                        {#if left <= 0n}
                            <strong>New paid work will be blocked.</strong>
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
                <Dialog.Footer class="grid grid-cols-2 sm:flex">
                    <Button
                        type="button"
                        variant="outline"
                        disabled={sending}
                        onclick={cancel}
                    >
                        Cancel
                    </Button>
                    <Button
                        type="submit"
                        disabled={sending || !!error || !!invalid || !period}
                    >
                        {sending ? "Saving…" : "Save budget"}
                    </Button>
                </Dialog.Footer>
            </div>
        </form>
    </Dialog.Content>
</Dialog.Root>
