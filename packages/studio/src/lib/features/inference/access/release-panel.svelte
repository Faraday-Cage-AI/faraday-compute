<script lang="ts">
    import { onDestroy } from "svelte";
    import { resolve } from "$app/paths";
    import { Button } from "#lib/components/ui/button/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { modelLabels } from "../model-labels.ts";
    import { fundingBlock } from "../funding.ts";
    import type { InferenceAlias, InferenceEndpoint } from "../types.ts";
    import { aliasTargets } from "./aliases.ts";
    import ReleaseAccess from "./release-access.svelte";
    import ReleaseEvidence from "./release-evidence.svelte";
    import ReleaseReceipts from "./release-receipts.svelte";
    import ReleaseTiming from "./release-timing.svelte";
    import {
        blocksAdvance,
        changeLabel,
        field,
        nextStage,
        savedCheck,
        checkUnresolved,
        type ShadowSubmission,
        type Release,
        type Preview,
        type Proposal,
        type Attempt,
        type Action,
    } from "./releases.ts";
    const {
        alias,
        current,
        refreshAlias,
    }: {
        alias: InferenceAlias;
        current: () => boolean;
        refreshAlias: () => Promise<void>;
    } = $props();
    const studio = useStudio();
    const label = $derived(modelLabels(studio));
    const root = $derived(
        "/v1/inference/aliases/" + encodeURIComponent(alias.name) + "/rollout",
    );
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    const active = () =>
        alive &&
        current() &&
        studio.workspaceId === "home" &&
        studio.workspace?.workspace_role !== "viewer";
    let busy = $state(false),
        opened = $state(false),
        error = $state(""),
        message = $state("");
    let record = $state.raw<Release>();
    let choices = $state.raw<InferenceEndpoint[]>([]);
    let review = $state.raw<{ body: Proposal; plan: Preview }>();
    let candidate = $state(""),
        reason = $state(""),
        samples = $state(10),
        quality = $state(95),
        errors = $state(1),
        p95 = $state(3000);
    let serverP95 = $state<number | undefined>();
    let prompt = $state(""),
        expected = $state(""),
        confirming = $state<{ id: string; passed: boolean }>();
    let submission = $state.raw<ShadowSubmission>();
    const receipt = $derived(submission?.receipt);
    const stage = $derived(record?.observed);
    const health = $derived(record?.health);
    const access = $derived(
        review?.plan.application_access ?? record?.application_access,
    );
    const accessBlocked = $derived(blocksAdvance(access, stage?.percent ?? 0));
    const fundingIssue = $derived.by(() => {
        if (stage) {
            const scope = record?.monthly_blocker;
            if (!scope) return "";
            if (scope === "unavailable") return "Can’t verify monthly usage.";
            const label = scope === "project" ? "Project" : "Workspace";
            return `${label} budget cannot cover a $${stage.candidate.reserve_usd} request hold.`;
        }
        const selected = choices.find((e) => e.config.name === candidate);
        return selected ? fundingBlock(selected) : "";
    });
    const measured = $derived(
        stage?.percent ? health?.metrics.candidate : health?.metrics.shadow,
    );
    const stale = $derived(record?.digest !== alias.digest);
    const valid = $derived(
        !fundingIssue &&
            Boolean(reason.trim()) &&
            (stage ||
                (choices.some((e) => e.config.name === candidate) &&
                    Number.isInteger(samples) &&
                    samples >= 1 &&
                    samples <= 1000000 &&
                    quality > 0 &&
                    quality <= 100 &&
                    errors >= 0 &&
                    errors < 100 &&
                    Number.isInteger(p95) &&
                    p95 >= 1 &&
                    p95 <= 3600000 &&
                    (serverP95 === undefined ||
                        (Number.isInteger(serverP95) &&
                            serverP95 >= 1 &&
                            serverP95 <= 3600000)))),
    );
    const awaitingReceipt = $derived(
        submission &&
            submission.stageId === stage?.stage_id &&
            (receipt
                ? checkUnresolved(receipt)
                : submission.passed === undefined),
    );
    const shadowValid = $derived(
        stage &&
            !fundingIssue &&
            !stage.percent &&
            !awaitingReceipt &&
            prompt.trim() &&
            expected.trim() &&
            prompt.length <= stage.candidate.max_input_chars,
    );
    async function read() {
        review = undefined;
        confirming = undefined;
        const url = submission
            ? root + "?shadow_request_id=" + encodeURIComponent(submission.id)
            : root;
        const state = await studio.api<Release>(url);
        if (!active()) return;
        // Keep a confirmed check separate from the current route. A later
        // failed refresh invalidates the gate but cannot undo a saved verdict.
        if (submission) {
            const saved = savedCheck(submission, state);
            if (saved)
                submission = {
                    ...submission,
                    receipt: saved,
                    error: undefined,
                };
        }
        // A monthly cap or an outstanding hold can change without a new route revision.
        await refreshAlias();
        if (!active()) return;
        if (
            stage?.stage_id !== state.observed?.stage_id ||
            record?.digest !== state.digest ||
            state.observed?.percent !== 0
        ) {
            prompt = "";
            expected = "";
        }
        record = state;
        if (!state.observed) {
            choices = [];
            const endpoints = await studio.api<InferenceEndpoint[]>(
                "/v1/inference/endpoints",
            );
            if (!active()) return;
            choices = aliasTargets(endpoints, alias).filter(
                (e) =>
                    e.config.name !== alias.endpoint &&
                    (state.checkpoint_rollouts
                        ? !e.config.aws &&
                          !e.config.shipment_policy &&
                          e.config.tool_calling === "disabled" &&
                          /^[a-f0-9]{64}$/.test(e.config.model_revision ?? "")
                        : e.config.name.startsWith("managed-") &&
                          e.config.aws?.service === "sagemaker") &&
                    !e.config.trace &&
                    e.budget?.enabled &&
                    e.budget.can_dispatch,
            );
        }
    }
    async function run(action: () => Promise<void>, write = false) {
        if (busy || !active()) return;
        busy = true;
        error = "";
        message = "";
        try {
            await action();
        } catch (cause) {
            if (active()) {
                // A failed refresh must never leave a previously passing gate actionable.
                if (action === read) record = undefined;
                error = cause instanceof Error ? cause.message : String(cause);
                if (write)
                    error += " Check the saved status before trying again.";
            }
        } finally {
            if (write && active()) {
                record = undefined;
                try {
                    await read();
                } catch {
                    if (active())
                        error =
                            "Could not confirm the saved status. Refresh before trying again.";
                }
            }
            busy = false;
        }
    }
    function preview(action: Action) {
        if (stale || !record || !valid || review) return;
        if (action === "advance" && accessBlocked) return;
        const body: Proposal = {
            action,
            id: crypto.randomUUID(),
            expected_digest: record.digest,
            reason: reason.trim(),
        };
        if (action === "shadow") {
            body.endpoint = candidate;
            body.policy = {
                min_samples: samples,
                min_score: quality / 100,
                max_error_rate: errors / 100,
                max_p95_ms: p95,
                max_service_p95_ms: serverP95,
            };
        }
        return run(async () => {
            const plan = await studio.post<Preview>(root + "/preview", body);
            if (!active() || body.expected_digest !== alias.digest) return;
            const requested = body.policy ?? stage?.policy;
            const limits = plan.desired.policy;
            if (
                !requested ||
                limits.min_samples !== requested.min_samples ||
                limits.min_score !== requested.min_score ||
                limits.max_error_rate !== requested.max_error_rate ||
                limits.max_p95_ms !== requested.max_p95_ms ||
                limits.max_service_p95_ms !== requested.max_service_p95_ms
            )
                throw new Error(
                    "Release limits changed. Refresh and review them again.",
                );
            review = { body, plan };
        });
    }
    function apply() {
        if (!review || stale || busy) return;
        const { body, plan } = review;
        review = undefined;
        return run(async () => {
            const result = await studio.post<Attempt>(root + "/apply", {
                ...body,
                approval_sha256: plan.approval_sha256,
            });
            if (!active()) return;
            if (result.status === "failed")
                error = result.outcome?.reason ?? "Verification failed.";
            else if (result.status === "applied") {
                reason = "";
                candidate = "";
                message = "Applied version " + result.outcome?.revision + ".";
            } else message = "Verification is still in progress.";
        }, true);
    }
    function replay() {
        if (stale || !record || !stage || !shadowValid) return;
        const body = {
            id: crypto.randomUUID(),
            expected_digest: record.digest,
            prompt,
            expected,
            max_tokens: stage.candidate.max_output_tokens,
        };
        const check = { id: body.id, stageId: stage.stage_id };
        return run(async () => {
            submission = check;
            prompt = "";
            expected = "";
            try {
                const outcome = await studio.post<{
                    request_id: string;
                    passed: boolean;
                }>(root + "/shadow", body);
                if (
                    active() &&
                    outcome.request_id === check.id &&
                    typeof outcome.passed === "boolean"
                )
                    submission = { ...check, passed: outcome.passed };
            } catch (cause) {
                // run() still refreshes this exact ID. Never repeat a paid request.
                if (active())
                    submission = {
                        ...check,
                        error:
                            cause instanceof Error
                                ? cause.message
                                : "Reply interrupted.",
                    };
            }
        }, true);
    }
    function grade() {
        if (!record || !confirming || stale || busy) return;
        const body = {
            request_id: confirming.id,
            passed: confirming.passed,
            expected_digest: record.digest,
        };
        confirming = undefined;
        return run(async () => {
            await studio.post(root + "/reviews", body);
            if (active()) message = "Outcome recorded.";
        }, true);
    }
</script>

<section
    class="flex min-w-0 flex-col gap-3 rounded-lg border p-3 text-sm"
    aria-label="Staged release"
    aria-busy={busy}
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <strong>Staged release</strong>
        <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onclick={() => {
                opened = true;
                return run(read);
            }}
        >
            {busy
                ? "Checking…"
                : opened
                  ? "Refresh release"
                  : alias.rollout
                    ? "Manage release"
                    : "Review candidates"}
        </Button>
    </div>
    {#if error}<p role="alert" class="break-words text-destructive">
            {error}
        </p>{/if}
    {#if message}<p role="status">{message}</p>{/if}
    <ReleaseReceipts
        record={stale ? undefined : record}
        {receipt}
        {submission}
        {busy}
        onSeparate={() => {
            submission = undefined;
        }}
    />
    {#if opened && record}
        {#if stale}
            <p role="alert">The model name changed. Refresh the release.</p>
        {:else}
            {#if stage}
                <div class="flex flex-col gap-1">
                    <strong class="break-all">
                        {!record.enabled ? "Paused · " : ""}{stage.percent
                            ? stage.percent + "% to candidate"
                            : "Shadow · no customer traffic to candidate"}
                    </strong>
                    <code class="text-xs break-all">
                        {stage.candidate.endpoint}
                    </code>
                    <p>
                        {measured?.correct ?? 0} correct / {measured?.reviewed ??
                            0} reviewed · Errors {measured?.failures ?? 0} / {measured?.total ??
                            0}
                    </p>
                    <ReleaseTiming
                        {measured}
                        baseline={health?.metrics.baseline}
                        shadow={stage.percent === 0}
                    />
                    {#if !review}<ReleaseEvidence {stage} />{/if}
                    {#if health?.blockers.length}
                        <div
                            role="status"
                            class="border-l-2 border-foreground/40 pl-2 text-xs"
                        >
                            <strong>Before advancing</strong>
                            <ul>
                                {#each health.blockers as reason (reason)}
                                    <li>{reason}</li>
                                {/each}
                            </ul>
                        </div>
                    {/if}
                </div>
            {/if}
            {#if access}
                <ReleaseAccess {access} blocked={accessBlocked} {busy} />
            {/if}
            {#if fundingIssue}
                <p role="status" class="text-sm">
                    {fundingIssue}
                    <a
                        href={resolve("/(app)/budgets")}
                        class="text-primary underline"
                    >
                        Review budgets
                    </a>
                    and refresh the release.
                </p>
            {/if}
            {#if review}
                {@const plan = review.plan.desired}
                <div class="flex flex-col gap-2 rounded-md border p-3">
                    <strong>
                        Review version {record.revision + 1} · {changeLabel(
                            plan,
                        )}
                    </strong>
                    <span class="break-all">
                        {#if plan.action === "rollback"}
                            Restore {plan.baseline.endpoint}
                        {:else}
                            {plan.baseline.endpoint} → {plan.candidate.endpoint}
                        {/if}
                    </span>
                    <p class="break-words">{plan.reason}</p>
                    {#if plan.action === "rollback"}
                        <p>
                            Restore the baseline and its budget binding.{record.enabled
                                ? ""
                                : " The name stays paused."}
                        </p>
                    {:else if plan.action === "shadow"}
                        <p>
                            Keep all customers on the baseline. Run approved
                            tests separately.
                        </p>
                    {:else if plan.final}
                        <p>
                            Keep 100% on the candidate and close the staged
                            release.
                        </p>
                    {:else}
                        <p>
                            Route {plan.percent}% of new requests to the
                            candidate. Check both grants for new callers.
                        </p>
                    {/if}
                    <ReleaseEvidence stage={plan} />
                    <code class="text-xs break-all">
                        Approval SHA-256 · {review.plan.approval_sha256}
                    </code>
                    <div class="flex flex-wrap gap-2">
                        <Button disabled={busy} onclick={apply}>
                            Approve and {changeLabel(plan)}
                        </Button>
                        <Button
                            variant="outline"
                            disabled={busy}
                            onclick={() => {
                                review = undefined;
                            }}
                        >
                            Back
                        </Button>
                    </div>
                </div>
            {:else if !stage && !choices.length}
                <p>
                    {#if record?.checkpoint_rollouts}
                        Register a second HTTP endpoint in this project with a
                        promoted checkpoint digest as its model revision.
                    {:else}
                        Start a second managed SageMaker model in this project
                        with the same approved data, limits and request hold.
                    {/if}
                </p>
            {:else}
                {#if stage && stage.percent === 0 && !awaitingReceipt && !fundingIssue}
                    <div class="flex min-w-0 flex-col gap-2 border-y py-3">
                        <strong>Check one approved example</strong>
                        <p class="text-xs text-muted-foreground">
                            Only the prompt goes to the candidate. We check for
                            an exact match after trimming both answers. One
                            request reserves ${stage.candidate.reserve_usd}.
                        </p>
                        <label>
                            Approved prompt<textarea
                                class={field}
                                disabled={busy || !record.enabled}
                                bind:value={prompt}
                                maxlength={Math.min(
                                    stage.candidate.max_input_chars,
                                    65536,
                                )}></textarea>
                        </label>
                        <label>
                            Expected answer<textarea
                                class={field}
                                disabled={busy || !record.enabled}
                                bind:value={expected}
                                maxlength={65536}></textarea>
                        </label>
                        <Button
                            variant="outline"
                            disabled={busy || !record.enabled || !shadowValid}
                            onclick={replay}
                        >
                            Run one shadow check
                        </Button>
                    </div>
                {:else if stage && health?.needs_review.length}
                    {@const entry = health.needs_review[0]}
                    <div class="flex flex-col gap-2 border-y py-3">
                        <strong>Review the next response</strong>
                        <p class="text-xs text-muted-foreground">
                            Match this ID in your application. Studio keeps the
                            verdict without the answer.
                        </p>
                        <code class="text-xs break-all">
                            {entry.request_id}
                        </code>
                        <span class="text-xs">
                            {timestamp(entry.finished_at)}
                        </span>
                        <div class="flex flex-wrap gap-2">
                            {#if confirming}
                                <Button disabled={busy} onclick={grade}>
                                    Confirm {confirming.passed
                                        ? "correct"
                                        : "incorrect"}
                                </Button>
                                <Button
                                    variant="ghost"
                                    disabled={busy}
                                    onclick={() => {
                                        confirming = undefined;
                                    }}
                                >
                                    Cancel
                                </Button>
                            {:else}
                                {#each [true, false] as passed (passed)}
                                    <Button
                                        variant="outline"
                                        disabled={busy}
                                        onclick={() => {
                                            confirming = {
                                                id: entry.request_id,
                                                passed,
                                            };
                                        }}
                                    >
                                        {passed ? "Correct" : "Incorrect"}
                                    </Button>
                                {/each}
                            {/if}
                        </div>
                    </div>
                {:else if !stage}
                    <label>
                        Candidate model
                        <select
                            disabled={busy}
                            class={field}
                            bind:value={candidate}
                        >
                            <option value="">Select a model</option>
                            {#each choices as endpoint (endpoint.config.name)}
                                <option value={endpoint.config.name}>
                                    {label(endpoint.config.name)}
                                </option>
                            {/each}
                        </select>
                    </label>
                    <div class="grid grid-cols-2 gap-2 text-xs">
                        <label>
                            Reviews per stage<input
                                disabled={busy}
                                type="number"
                                class={field}
                                min="1"
                                max="1000000"
                                bind:value={samples}
                            />
                        </label>
                        <label>
                            Min correct (%)<input
                                disabled={busy}
                                type="number"
                                class={field}
                                min="0.01"
                                max="100"
                                step="0.01"
                                bind:value={quality}
                            />
                        </label>
                        <label>
                            Max errors (%)<input
                                disabled={busy}
                                type="number"
                                class={field}
                                min="0"
                                max="99.99"
                                step="0.01"
                                bind:value={errors}
                            />
                        </label>
                        <label>
                            Max dispatch p95 (ms)<input
                                disabled={busy}
                                type="number"
                                class={field}
                                min="1"
                                max="3600000"
                                bind:value={p95}
                            />
                        </label>
                        <label class="col-span-2">
                            Max server p95 including queue time (ms)<input
                                disabled={busy}
                                type="number"
                                class={field}
                                min="1"
                                max="3600000"
                                placeholder="Optional"
                                bind:value={serverP95}
                            />
                        </label>
                    </div>
                    <p class="text-xs text-muted-foreground">
                        Limits stay fixed through shadow, 10%, 50% and 100%.
                        Each step needs approval.
                    </p>
                {/if}
                <label>
                    Reason for change<input
                        disabled={busy}
                        class={field}
                        maxlength={1000}
                        bind:value={reason}
                    />
                </label>
                <div class="flex flex-wrap gap-2">
                    <Button
                        disabled={busy ||
                            !valid ||
                            !record.enabled ||
                            !!awaitingReceipt ||
                            accessBlocked ||
                            Boolean(health?.blockers.length) ||
                            !!confirming}
                        onclick={() => preview(stage ? "advance" : "shadow")}
                    >
                        Review {stage
                            ? nextStage[stage.percent]
                            : "shadow stage"}
                    </Button>
                    {#if stage}
                        <Button
                            variant="outline"
                            disabled={busy || !valid || !!confirming}
                            onclick={() => preview("rollback")}
                        >
                            Review rollback
                        </Button>
                    {/if}
                </div>
            {/if}
            {#if record.attempts.length}
                <details class="text-xs">
                    <summary class="cursor-pointer">
                        Recent approvals · {record.attempts[0].status}
                    </summary>
                    {#each record.attempts as item (item.id)}
                        <div
                            class="mt-2 flex flex-col gap-1 border-t pt-2 break-words"
                        >
                            <strong>
                                {changeLabel(item.desired)} · {item.status}{item
                                    .outcome?.revision
                                    ? " · v" + item.outcome.revision
                                    : ""}
                            </strong>
                            <span>
                                {item.actor} · {timestamp(item.submitted_at)}
                            </span>
                            <span>{item.desired.reason}</span>
                            {#if item.outcome?.reason}<span>
                                    {item.outcome.reason}
                                </span>{/if}
                        </div>
                    {/each}
                </details>
            {/if}
        {/if}
    {/if}
</section>
