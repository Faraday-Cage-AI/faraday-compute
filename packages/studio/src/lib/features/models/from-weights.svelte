<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import LaunchBlockers from "#lib/features/training/launch-blockers.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import {
        managedMoney,
        sessionDuration,
        submitManagedRun,
        trainingProfile,
    } from "#lib/features/training/managed.ts";
    import type {
        CapacityBlock,
        ManagedRunRequestRecord,
        ManagedSubmission,
        ManagedWorkflow,
    } from "#lib/features/training/types.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import type { TrainedModel } from "./types.ts";

    type Quote = {
        request: ManagedSubmission & ManagedRunRequestRecord;
        profile_sha256: string;
        workflow: ManagedWorkflow;
        reserved: boolean;
        compute_hold_usd: string;
        inference_hold_usd: string;
        next_action: string;
        launch_blocked?: CapacityBlock;
        launch_blockers?: CapacityBlock[];
    };
    let { model, close }: { model: TrainedModel; close: () => void } = $props();
    const studio = useStudio();
    const epoch = studio.epoch;
    const key = studio.detail?.key;
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    const current = () =>
        alive &&
        studio.connected &&
        studio.epoch === epoch &&
        studio.detail?.key === key;
    const catalog = $derived(studio.managed.catalog);
    const instances = $derived(catalog?.compute_rate?.instance_types ?? []);
    let instance = $state("");
    let steps = $state<number | undefined>(undefined);
    const count = $derived(steps ?? model.training?.steps ?? 64);
    let busy = $state(false);
    let issue = $state("");
    let quote = $state.raw<Quote | null>(null);
    const valid = $derived(
        Number.isInteger(count) && count > 0 && count <= 10000,
    );
    const disabled = $derived(
        busy || !studio.connected || !!studio.managed.pending,
    );
    const digest = (v: unknown) =>
        typeof v === "string" && /^[a-f0-9]{64}$/.test(v);
    function verify(q: Quote, id: string) {
        const r = q.request,
            w = q.workflow,
            from = r.weights_from;
        const limits = w.limits_usd;
        const money = (n: unknown) =>
            typeof n === "string" && /^\d{1,10}(\.\d{1,6})?$/.test(n)
                ? Math.round(Number(n) * 1e6)
                : NaN;
        const profile = trainingProfile(studio.managed.catalog, q);
        if (
            !profile ||
            w.profile_sha256 !== profile ||
            !digest(w.version_sha256) ||
            q.reserved !== false ||
            r.id !== id ||
            r.source?.id !== model.source.id ||
            r.source?.kind !== "datasets" ||
            r.model !== model.base_model ||
            (r.instance_type ?? "") !== instance ||
            (instance && !instances.includes(instance)) ||
            r.recipe.method !== "sft" ||
            r.recipe.max_steps !== count ||
            r.serving_requests !== 0 ||
            !from ||
            from.run_id !== model.id ||
            !digest(from.model_sha256) ||
            from.model_sha256 !== model.model_sha256 ||
            from.model_sha256 !== w.model_sha256 ||
            from.artifact_sha256 !== model.artifact_sha256 ||
            !digest(from.artifact_sha256) ||
            from.test_sha256 !== model.evaluation?.dataset_sha256 ||
            !digest(from.test_sha256) ||
            w.test_file_sha256 !== from.test_sha256 ||
            w.serving_requests !== 0 ||
            money(limits.requests) !== 0 ||
            money(q.inference_hold_usd) !== 0 ||
            money(limits.training) !== money(r.max_training_usd) ||
            money(limits.evaluation_and_serving) !== money(r.max_serving_usd) ||
            money(limits.combined) !==
                money(q.compute_hold_usd) + money(limits.archive ?? "0") ||
            money(q.compute_hold_usd) !==
                money(limits.training) + money(limits.evaluation_and_serving) ||
            !r.training_timeout_seconds ||
            !r.serving_seconds
        )
            throw new Error(
                "This estimate doesn’t match the selected checkpoint. Review it again.",
            );
        return profile;
    }
    async function review() {
        if (!current() || disabled || !valid) return;
        busy = true;
        issue = "";
        quote = null;
        const id = crypto.randomUUID();
        try {
            const q = await studio.post<Quote>(
                "/v1/managed-runs/prepare?include_blocked=true",
                {
                    id,
                    name: "sft-" + model.id.slice(0, 8),
                    start_from: model.id,
                    ...(instance ? { instance_type: instance } : {}),
                    dataset: model.source.id,
                    method: "sft",
                    model: model.base_model,
                    max_steps: count,
                    serving_requests: 0,
                },
            );
            if (!current()) return;
            verify(q, id);
            quote = q;
        } catch (e) {
            if (current())
                issue =
                    e instanceof Error ? e.message : "Couldn’t check the cost.";
        } finally {
            busy = false;
        }
    }
    async function submit(q: Quote) {
        if (
            !current() ||
            disabled ||
            q !== quote ||
            q.launch_blocked ||
            q.next_action !== "approve_training"
        )
            return;
        busy = true;
        issue = "";
        try {
            const profile = verify(q, q.request.id);
            const run = await submitManagedRun(
                studio,
                q.request,
                "/v1/managed-runs",
                profile,
                q.workflow.version_sha256,
            );
            if (!studio.connected || epoch !== studio.epoch) return;
            if (
                !run ||
                run.request?.weights_from?.run_id !== model.id ||
                run.request.weights_from.model_sha256 !== model.model_sha256 ||
                run.request.serving_requests !== 0
            ) {
                studio.notify(
                    "Check this run in Training before trying again.",
                    true,
                );
                return;
            }
            if (current()) openManagedRun(studio, run);
        } catch (e) {
            if (current())
                issue =
                    e instanceof Error
                        ? e.message
                        : "Check this run in Training.";
        } finally {
            busy = false;
            quote = null;
        }
    }
</script>

<section
    aria-label="Train from saved weights"
    class="grid gap-3 rounded-md border p-4 text-sm"
>
    <div>
        <strong>New LoRA run · SFT</strong>
        <p class="mt-1 text-muted-foreground">
            Start at step 0 with a fresh optimizer. Use the same data and test
            cases, then stop after evaluation.
        </p>
    </div>
    {#if quote}
        {@const q = quote}
        <div class="grid gap-1">
            <strong>
                {count} new steps · {managedMoney(
                    q.workflow.limits_usd.combined,
                )} maximum hold
            </strong>
            <div class="break-words">
                SageMaker · {catalog?.profile || q.profile_sha256.slice(0, 8)} · {q
                    .request.instance_type ||
                    instances.join(" or ") ||
                    "Workspace GPU"}
            </div>
            <div class="text-muted-foreground">
                Training {managedMoney(q.request.max_training_usd)} · Evaluation {managedMoney(
                    q.request.max_serving_usd,
                )}
                {#if q.workflow.limits_usd.archive}
                    · Archive {managedMoney(q.workflow.limits_usd.archive)}{/if}
            </div>
            <div class="text-muted-foreground">
                Up to {sessionDuration(q.request.training_timeout_seconds!)} to train
                and {sessionDuration(q.request.serving_seconds!)} to evaluate. The
                hold includes cleanup.
            </div>
        </div>
        {#if q.launch_blocked}
            <LaunchBlockers
                first={q.launch_blocked}
                checks={q.launch_blockers}
            />
        {:else if q.next_action !== "approve_training"}
            <p role="status">Review the evaluation policy before training.</p>
        {/if}
        <div class="flex flex-wrap gap-2">
            {#if q.launch_blocked}
                <Button size="sm" {disabled} onclick={review}>
                    Check again
                </Button>
            {:else if q.next_action === "approve_training"}
                <Button size="sm" {disabled} onclick={() => submit(q)}>
                    {busy ? "Starting…" : "Start new run"}
                </Button>
            {/if}
            <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onclick={() => {
                    quote = null;
                    issue = "";
                }}
            >
                Edit steps
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onclick={close}>
                Cancel
            </Button>
        </div>
    {:else}
        <div class="flex flex-wrap items-end gap-2">
            <label class="grid gap-1">
                New steps
                <Input
                    type="number"
                    min={1}
                    max={10000}
                    step={1}
                    class="w-28"
                    value={count}
                    disabled={busy}
                    oninput={(event) => {
                        steps = event.currentTarget.valueAsNumber;
                        issue = "";
                    }}
                />
            </label>
            {#if instances.length > 1}
                <label class="grid min-w-0 gap-1">
                    GPU
                    <select
                        class="h-9 rounded-md border border-input bg-background px-2 text-sm"
                        bind:value={instance}
                        disabled={busy}
                    >
                        <option value="">Automatic</option>
                        {#each instances as item (item)}
                            <option value={item}>{item}</option>
                        {/each}
                    </select>
                </label>
            {/if}
            <Button disabled={disabled || !valid} onclick={review}>
                {busy ? "Checking…" : "Review cost"}
            </Button>
            <Button variant="ghost" disabled={busy} onclick={close}>
                Cancel
            </Button>
        </div>
        {#if !valid}<p role="alert">Enter 1 to 10,000 whole steps.</p>{/if}
    {/if}
    {#if issue}<p role="alert">{issue}</p>{/if}
    {#if studio.managed.pending && !busy}<p role="status">
            Check the previous submission in Training first.
        </p>{/if}
</section>
