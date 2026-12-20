<script lang="ts">
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        amountPattern,
        checkDraft,
        decimal,
        remaining,
        type Summary,
        type Policy,
    } from "./budget.ts";
    import { untrack } from "svelte";

    let {
        initial,
        done,
        cancel,
    }: {
        initial: Summary;
        done: (summary: Summary) => void;
        cancel: () => void;
    } = $props();
    const studio = useStudio();
    const original = untrack(() => initial);
    let draft = $state<Policy>({
        limit_usd:
            original.limit_usd === undefined ? "" : decimal(original.limit_usd),
        reset_day: original.reset_day,
        storage_reserve_usd: decimal(original.storage_reserve_usd),
        projects: original.projects.map(({ project, limit_usd }) => ({
            project,
            limit_usd: decimal(limit_usd),
        })),
    });
    let sending = $state(false);
    let error = $state("");
    const invalid = $derived(checkDraft(draft));
    const left = $derived(invalid ? null : remaining(original, draft));
    const workspace = untrack(() => studio.epoch);
    async function save(event: SubmitEvent) {
        event.preventDefault();
        if (
            sending ||
            invalid ||
            error ||
            workspace !== studio.epoch ||
            studio.workspace?.workspace_role !== "admin"
        )
            return;
        sending = true;
        try {
            const updated = await studio.post<Summary>("/v1/workspace-budget", {
                ...draft,
                expected_revision: original.revision,
            });
            if (
                workspace !== studio.epoch ||
                studio.workspace?.workspace_role !== "admin"
            )
                return;
            if (updated.revision !== original.revision + 1) throw new Error();
            done(updated);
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
        class="max-h-[90dvh] overflow-y-auto sm:max-w-lg"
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
                        Set aside funds for storage. Provider storage fees are
                        not tracked automatically.
                    </p>
                </div>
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
                    {#each draft.projects as project, i (project)}
                        <div
                            class="grid grid-cols-[minmax(0,1fr)_minmax(0,.8fr)_auto] items-center gap-1"
                        >
                            <Input
                                required
                                maxlength={63}
                                placeholder="Project"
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
                    {/each}
                </div>
                <div class="rounded-lg bg-muted p-3" aria-live="polite">
                    {#if left !== null}
                        {#if left <= 0n}
                            <strong>New paid work will be blocked.</strong>
                        {:else}
                            <div class="flex flex-wrap justify-between gap-1">
                                Available after saving <strong>
                                    {budgetMoney(Number(left) / 1000000)}
                                </strong>
                            </div>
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
            <Dialog.Footer class="mt-5">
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
                    disabled={sending || !!error || !!invalid}
                >
                    {sending ? "Saving…" : "Save budget"}
                </Button>
            </Dialog.Footer>
        </form>
    </Dialog.Content>
</Dialog.Root>
