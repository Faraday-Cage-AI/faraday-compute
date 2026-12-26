import { ApiError } from "#lib/api/errors.ts";
import type { PollTick } from "#lib/polling/registry.ts";
import { RunUpdates, pairedRead } from "./run-updates.ts";
export { managedUpdatesInterrupted } from "./run-updates.ts";
import { modelServingLabels } from "#lib/features/models/status.ts";
import {
    sameOwner,
    supportsSavedServing,
    type CustomerCompute,
} from "./customer-compute.ts";
import {
    filtered,
    labelStatus,
    timestamp,
    type StatusTone,
} from "#lib/format/index.ts";
import { capacityExport } from "./checkpoint-recovery.ts";
import { recordName } from "#lib/features/models/identity.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { Detail } from "#lib/state/types.ts";
import type {
    CheckedManagedRun,
    EvaluationCase,
    ManagedCatalog,
    ManagedEvaluationResult,
    ManagedPending,
    ManagedProgress,
    ManagedRun,
    ManagedState,
    ManagedSubmission,
} from "./types.ts";

/**
 * Poll key of managed run updates. Started with scope `"detail"` while a run's detail
 * view is open, and `"page"` while the run list is shown.
 */
export const managedPoll = "training.managed";

/** A method a managed run can train with. Other plan methods are not offered here. */
export type ManagedMethod = "sft" | "dpo" | "reward" | "grpo";

/** Managed run methods with their labels, in the order the run form offers them. */
export const managedMethodLabels: Readonly<Record<ManagedMethod, string>> = {
    sft: "SFT · examples",
    dpo: "DPO · preferences",
    reward: "RLHF 1 · Train reward model",
    grpo: "RLHF 2 · Train policy (GRPO)",
};

/** Whether `method` can be used for a managed run. */
export function isManagedMethod(method: unknown): method is ManagedMethod {
    return (
        typeof method === "string" && Object.hasOwn(managedMethodLabels, method)
    );
}

/** "Inference session" for a serving session, else the method's label or its name. */
export function managedMethodLabel(run: Partial<ManagedRun>): string {
    if (run.evaluation_only === "base") return "Base model check";
    if (run.evaluation_only === "checkpoint") return "Checkpoint recheck";
    if (run.serving_from) return "Inference session";
    return recipeLabel(run.request?.recipe?.method);
}

export function recipeLabel(method: unknown): string {
    if (method === "grpo_env") return "Harbor RL · LoRA";
    if (method === "sft_env") return "Workflow SFT · LoRA";
    return isManagedMethod(method)
        ? managedMethodLabels[method]
        : String(method ?? "");
}

/** Phases after which a run no longer changes on its own. */
export const managedTerminal: ReadonlySet<string> = new Set([
    "stopped",
    "failed",
    "evaluation_failed",
    "artifact_ready",
]);

export function managedActive(run: Partial<ManagedRun>): boolean {
    return !managedTerminal.has(run.phase ?? "");
}

const statusLabels: Record<string, string> = {
    queued: "Queued",
    training: "Training",
    verifying: "Checking weights",
    candidate: "Starting evaluation",
    evaluating: "Evaluating",
    serving: "Serving",
    stopped: "Stopped",
    failed: "Failed",
    evaluation_failed: "Below quality threshold",
    artifact_ready: "Weights ready",
    attention: "Needs attention",
    stopping: "Stopping",
};

function blockedRequests(run: Partial<ManagedRun>) {
    return (
        run.phase === "serving" &&
        !run.stop_requested &&
        run.request_state !== undefined &&
        run.request_state !== "serving"
    );
}

/** The run's status badge text. A serving session checks saved weights while staging. */
export function managedStatusLabel(run: Partial<ManagedRun>): string {
    if (run.stop_requested && managedActive(run)) return "Stopping";
    if (blockedRequests(run)) {
        const state = run.request_state ?? "";
        return Object.hasOwn(modelServingLabels, state)
            ? modelServingLabels[state]
            : "Requests blocked";
    }
    const phase = run.phase ?? "";
    if (
        phase === "failed" &&
        (run.progress?.capacity_retry || capacityExport(run))
    )
        return "GPU unavailable";
    const state = run.progress?.provider_status;
    if (phase === "training" || phase === "candidate") {
        if (state === "quota_wait") return "Waiting for AWS quota";
        if (state === "allocating") return "Waiting for GPU";
    }
    if (phase === "training") {
        if (state === "loading_data") return "Loading training data";
        if (state === "saving_weights") return "Saving weights";
    }
    if (phase === "staging")
        return run.serving_from ? "Checking weights" : "Preparing data";
    if (phase === "candidate") {
        if (state === "loading_model") return "Loading model";
        if (state === "ready") return "Model ready";
        return "Preparing model";
    }
    return Object.hasOwn(statusLabels, phase)
        ? statusLabels[phase]
        : labelStatus(run.phase);
}

export function managedStatusTone(run: Partial<ManagedRun>): StatusTone {
    if (
        blockedRequests(run) ||
        (run.phase === "failed" && run.progress?.capacity_retry)
    )
        return "warn";
    if (run.phase === "serving" || run.phase === "artifact_ready")
        return "good";
    return ["failed", "evaluation_failed", "attention"].includes(
        run.phase ?? "",
    )
        ? "bad"
        : "";
}

/** A recorded amount in dollars, or "Unrecorded". Only for display. */
export function managedMoney(value: unknown): string {
    return value === null || value === undefined
        ? "Unrecorded"
        : `$${Number(value).toLocaleString(undefined, { maximumFractionDigits: 6 })}`;
}

export function capacityNotice(
    block: import("./types.ts").CapacityBlock,
    admin = false,
): string {
    if (block.reason === "model_files")
        return "Model files are unavailable for new training. Verify the model in Training or use a matching checkpoint.";
    if (block.reason === "active_runs")
        return "All run slots are in use. Check again when another run finishes.";
    if (block.reason === "workspace" || block.reason === "project")
        return `This run needs ${managedMoney(block.required_usd)}. The monthly ${block.reason} budget has ${managedMoney(block.available_usd)} left. ${admin ? "You can edit monthly limits in Budgets." : "Ask an admin to review Budgets."} Nothing reserved.`;
    const name = block.reason === "requests" ? "Inference" : "Compute";
    return (
        name +
        " needs " +
        managedMoney(block.required_usd) +
        ". " +
        managedMoney(block.available_usd) +
        " is available. Nothing reserved."
    );
}

/** Only a verified decimal balance can clear an existing training warning. */
export function computeAmount(value: unknown): value is string {
    return (
        typeof value === "string" &&
        /^\d{1,16}(?:\.\d{1,6})?$/.test(value) &&
        managedMicros(value) <= 1_000_000_000_000_000n
    );
}

export function managedMicros(value: string | number): bigint {
    const [whole, fraction = ""] = String(value).split(".");
    if (!/^\d+$/.test(whole) || !/^\d{0,6}$/.test(fraction))
        throw new Error("Invalid compute rate");
    return BigInt(whole) * 1000000n + BigInt(fraction.padEnd(6, "0"));
}

/**
 * The allowance `seconds` of compute at the hourly `rate` needs, plus `overhead`, as a
 * decimal string with six places. Computed in integer micro-dollars and rounded up, so
 * the allowance is never below what the server reserves.
 */
export function managedCost(
    rate: string | number,
    seconds: number,
    overhead: string | number = "0",
): string {
    const amount =
        (managedMicros(rate) * BigInt(seconds) + 3599n) / 3600n +
        managedMicros(overhead);
    return `${amount / 1000000n}.${String(amount % 1000000n).padStart(6, "0")}`;
}

/** What the notice about an interrupted submission says, or null when none is pending. */
export function managedPendingNotice(
    managed: ManagedState,
): { title: string; message: string; hint: string } | null {
    const pending = managed.pending;
    if (!pending || pending.operation === "submitting") return null;
    return {
        title: "Check your last submission",
        message: "Studio could not confirm whether this run started.",
        hint: "Retry can start the run and reserve its budget. It keeps the same ID and settings.",
    };
}

export type ManagedAvailability =
    /** The run list could not be read. Offer a retry. */
    | { kind: "error"; message: string }
    /** Compute is not connected. Offer compute setup and show `reason` as details. */
    | { kind: "setup"; status: string; reason: string }
    /** Runs execute on the local CPU qualification backend. */
    | { kind: "local"; message: string }
    | { kind: "ready" };

export function managedAvailability(
    managed: ManagedState,
): ManagedAvailability {
    const catalog = managed.catalog;
    if (managed.error) return { kind: "error", message: managed.error };
    if (!catalog?.available)
        return {
            kind: "setup",
            status: catalog?.customer_setup_only
                ? "Compute setup only"
                : "Compute not connected",
            reason: catalog?.reason || "Managed compute is not configured.",
        };
    return catalog.execution === "local-qualification"
        ? {
              kind: "local",
              message:
                  "Local CPU qualification · Synthetic data only · No external compute charge",
          }
        : { kind: "ready" };
}

/** What the tenant may still spend, as the allowance strip under the tabs shows it. */
export interface ManagedAllowanceSummary {
    /** "$12.5 available", or "Run history full". */
    compute: string;
    /** "4 requests left", "Paused" or "Unavailable". */
    inference: string;
    /** "1 / 2", with " · At capacity" once no more runs can start. */
    activeRuns: string;
    atCapacity: boolean;
    syntheticOnly: boolean;
}

/** The catalog's compute and inference allowance, or null when it reports none. */
export function managedAllowance(
    catalog: ManagedCatalog | null,
): ManagedAllowanceSummary | null {
    const cost = catalog?.compute_allowance;
    if (!cost) return null;
    const requests = catalog.inference_allowance;
    const atCapacity = cost.active_runs >= cost.max_active_runs;
    const remaining = Number(requests?.remaining_requests);
    return {
        compute: cost.history_full
            ? "Run history full"
            : `${managedMoney(cost.available_usd)} available`,
        inference: !requests
            ? "Unavailable"
            : !requests.enabled
              ? "Paused"
              : `${remaining.toLocaleString()} ${remaining === 1 ? "request" : "requests"} left`,
        activeRuns:
            `${cost.active_runs} / ${cost.max_active_runs}` +
            (atCapacity ? " · At capacity" : ""),
        atCapacity,
        syntheticOnly: Boolean(catalog.synthetic_only),
    };
}

const runIdentity = (id: string) => id.replaceAll("-", "").toLowerCase();

/** A copied submission UUID has dashes. Stored run and model IDs are compact. */
export function managedIdQuery(query: string): string {
    const text = query.trim().toLowerCase();
    return /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(text)
        ? runIdentity(text)
        : text;
}

/** Only a complete run ID may be sent to the individual run endpoint. */
export function exactManagedId(query: string): string | null {
    const id = managedIdQuery(query);
    return /^[a-f0-9]{32}$/.test(id) ? id : null;
}

/** Runs matching the search text, the base model and the status filters together. */
export function matchingManagedRuns(
    managed: ManagedState,
    filter: string,
): ManagedRun[] {
    return filtered(
        managed.items,
        (r) =>
            `${r.request?.name ?? ""} ${r.request?.model ?? ""} ${r.id} ${r.request?.recipe?.method ?? ""}`,
        managedIdQuery(filter),
    ).filter(
        (r) =>
            (!managed.model || r.request?.model === managed.model) &&
            (managed.filter === "all" ||
                (managed.filter === "active") === managedActive(r)),
    );
}

/** The base models to filter by, sorted. The selected one stays even without runs. */
export function managedModelChoices(managed: ManagedState): string[] {
    const models = [
        ...managed.items.map((r) => r.request?.model ?? ""),
        managed.model,
    ].filter(Boolean);
    return [...new Set(models)].sort();
}

/**
 * The count under the run list, such as "1 run of 3", and whether any filter is active,
 * which offers "Clear filters".
 */
export function managedListSummary(
    managed: ManagedState,
    filter: string,
): { text: string; filtered: boolean } {
    const count = matchingManagedRuns(managed, filter).length;
    const total = managed.items.length;
    const active = Boolean(filter || managed.model || managed.filter !== "all");
    return {
        text:
            `${count} ${count === 1 ? "run" : "runs"}${active ? ` of ${total}` : ""}` +
            (total === 100 ? " · Latest 100 loaded" : ""),
        filtered: active,
    };
}

/** Resets the search text, base model and status filters. The loaded runs stay. */
export function clearManagedFilters(studio: Studio): void {
    studio.managed.filter = "all";
    studio.managed.model = "";
    studio.filter = "";
}

/** "Updated 14:05" for the last successful read, or empty before one. */
export function managedCheckedTime(checkedAt: number | null): string {
    return checkedAt
        ? `Updated ${new Date(checkedAt).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`
        : "";
}

/** The run, when it has every part Studio relies on. Throws otherwise. */
export function validateManagedRun(run: unknown): CheckedManagedRun {
    const r = run as Partial<ManagedRun> | null;
    if (
        !r ||
        typeof r.id !== "string" ||
        !/^[a-f0-9]{32}$/.test(r.id) ||
        !Number.isInteger(r.revision) ||
        !r.request ||
        !r.progress ||
        !Array.isArray(r.compute)
    )
        throw new Error("Run response is incomplete. Check its status again.");
    return r as CheckedManagedRun;
}

function runForId(reply: unknown, id: string) {
    const run = validateManagedRun(reply);
    if (run.id !== runIdentity(id))
        throw new Error("Run identity was not confirmed.");
    return run;
}

/**
 * Puts `run` first among the loaded runs, newest first, keeping at most 100. Returns
 * false, changing nothing, when a newer revision is already loaded. Throws when the
 * response is incomplete.
 */
export function upsertManagedRun(managed: ManagedState, run: unknown): boolean {
    const checked = validateManagedRun(run);
    const previous = managed.items.find((r) => r.id === checked.id);
    if (previous && (previous.revision ?? -1) > checked.revision) return false;
    managed.items = [
        checked,
        ...managed.items.filter((r) => r.id !== checked.id),
    ]
        .sort((a, b) =>
            String(b.created_at ?? "").localeCompare(
                String(a.created_at ?? ""),
            ),
        )
        .slice(0, 100);
    return true;
}

export function newManagedState(): ManagedState {
    return {
        catalog: null,
        items: [],
        tab: "runs",
        listUpdates: new RunUpdates(),
        filter: "all",
        model: "",
        checkedAt: null,
        pending: null,
        error: "",
    };
}

export async function readManagedState(
    studio: Studio,
    includeWorkspacePolicy = false,
    signal?: AbortSignal,
): Promise<Pick<ManagedState, "catalog" | "items" | "checkedAt" | "error">> {
    const [catalog, runs] = await pairedRead(
        studio.api<ManagedCatalog | null>(
            includeWorkspacePolicy
                ? "/v1/managed-runs/catalog?include_workspace_policy=true"
                : "/v1/managed-runs/catalog",
            { signal },
        ),
        studio.api<{ items: ManagedRun[] } | null>("/v1/managed-runs", {
            signal,
        }),
    );
    if (
        !catalog ||
        !Array.isArray(catalog.models) ||
        !Array.isArray(runs?.items)
    )
        throw new Error("Training runs could not be loaded.");
    return { catalog, items: runs.items, checkedAt: Date.now(), error: "" };
}

/** A partial workspace refresh must not discard the training gateway's wait. */
export async function readTrainingOverview(studio: Studio) {
    // A workspace refresh can still update other panels during Retry-After.
    if (studio.managed.listUpdates.remaining) return {};
    const listUpdates = new RunUpdates();
    try {
        return { ...(await readManagedState(studio)), listUpdates };
    } catch (error) {
        listUpdates.interrupted(error);
        return {
            listUpdates,
            error: "Training runs could not be loaded. Showing the last saved state.",
        };
    }
}

export function stopManagedPolling(studio: Studio): void {
    studio.polls.stop(managedPoll);
}

const providerMessages: Record<string, string> = {
    quota_wait:
        "AWS GPU quota is full. Studio will retry within this run’s time limit using the same budget hold.",
    allocating: "Waiting for GPU capacity.",
    loading_data: "Loading training data.",
    optimizing: "Training your model.",
    saving_weights: "Saving model weights.",
    loading_model: "Loading the model for evaluation.",
    ready: "Model loaded. Evaluation is next.",
};

const phaseMessages: Record<string, string> = {
    queued: "Waiting for a worker.",
    staging: "Checking permissions and preparing the training partition.",
    training: "Preparing training. Steps appear when the worker reports them.",
    verifying: "Verifying the exported model and adapter.",
    candidate: "Starting the model privately for evaluation.",
    evaluating: "Testing held-out examples before enabling inference.",
    serving: "Evaluation passed. Your model is accepting requests.",
    evaluation_failed:
        "Inference stayed off. Review the evaluation before retraining.",
    artifact_ready:
        "Reward model saved. Choose GRPO with the same dataset and base model to train a policy.",
    stopped:
        "Workers stopped. Saved weights and results remain available while source permissions allow access.",
    failed: "The run could not finish. Review its activity before starting another run.",
    attention:
        "An operator needs to reconcile this run. Check its activity or stop it.",
    stopping: "Waiting for worker cleanup.",
};

const failureLabels = new Map([
    ["length_limit", "Hit the output limit"],
    ["empty_reply", "Empty replies"],
    ["non_text", "Refusals or non-text replies"],
    ["invalid_response", "Invalid replies"],
    ["invalid_usage", "Invalid token counts"],
    ["incomplete_batch", "Cases in incomplete batches"],
    ["timeout", "Timed out"],
    ["request_failed", "Request errors"],
]);

function failureCounts(result: ManagedEvaluationResult) {
    const counts = result.failure_counts;
    if (!counts || !result.errors) return;
    let total = 0;
    for (const [key, n] of Object.entries(counts)) {
        if (!failureLabels.has(key) || !Number.isSafeInteger(n) || n < 1)
            return;
        total += n;
    }
    if (total === result.errors && total + result.passed <= result.total)
        return counts;
}

function failureRows(result: ManagedEvaluationResult): [string, string][] {
    const counts = failureCounts(result);
    if (!counts) return [];
    const rows: [string, string][] = [
        [
            "Incorrect finished answers",
            String(result.total - result.passed - (result.errors ?? 0)),
        ],
    ];
    for (const [key, label] of failureLabels)
        if (counts[key]) rows.push([label, String(counts[key])]);
    return rows;
}

/** Normal shutdowns need one status line. Preserve unexpected provider errors. */
export function managedStopMessage(
    run: Partial<ManagedRun>,
): string | undefined {
    if (run.phase !== "stopped") return;
    switch (run.progress?.reason) {
        case "Evaluation passed. Saved without serving.":
            if (run.progress.evaluation?.gate_passed)
                return "Evaluation passed. The GPU stopped without serving requests.";
            return;
        case "Serving request limit reached":
            return "The GPU stopped at the request limit.";
        case "Idle limit reached":
            return "The GPU stopped at the idle limit.";
    }
}

/** The sentence under the run's status, explaining what happens now. */
export function managedRunMessage(
    run: Partial<ManagedRun>,
    rechecked = false,
): string {
    const phase = run.phase ?? "";
    const retry = run.progress?.capacity_retry;
    if (phase === "failed" && retry && !rechecked) {
        if ("run_id" in retry)
            return run.workflow?.serving_requests === 0
                ? "Training finished. Open the retry to check the private evaluation. Inference stays off."
                : "Training finished. Open the retry to check evaluation and serving with the saved weights.";
        return {
            budget: "The remaining budget could not cover the retry. The weights are saved.",
            expired:
                "The retry window closed before AWS cleanup finished. The weights are saved.",
            stopped: "Retry canceled. The weights are saved.",
            review: "The retry could not be approved. Review the saved model and current limits.",
        }[retry.blocked];
    }
    if (capacityExport(run))
        return "Training saved the weights. AWS had no GPU for the original evaluation.";
    const stopped = managedStopMessage(run);
    if (stopped) return stopped;
    if (run.evaluation_only && phase === "stopped" && run.progress?.evaluation)
        return "Evaluation saved. The GPU has stopped.";
    if (
        phase === "stopped" &&
        !run.progress?.evaluation &&
        !run.progress?.artifact
    )
        return run.serving_from
            ? "No evaluation was recorded for this session."
            : "No model export or evaluation was recorded for this run.";
    if (run.evaluation_only && phase === "evaluating")
        return "Scoring the original test cases. The GPU stops after grading.";
    if (phase === "evaluation_failed") {
        const result = run.progress?.evaluation;
        const errors = result?.errors ?? 0;
        const counts = result && failureCounts(result);
        if (result?.raw_orders?.false_release)
            return "Inference stayed off. The model marked a held order for shipment. Check reservations and QA grades.";
        if (result?.raw_orders?.invalid)
            return "Inference stayed off. Every raw order needs a ship or hold answer.";
        if (counts?.length_limit)
            return `Inference stayed off. ${counts.length_limit} of ${result?.total} replies hit the output limit. Check the reply length and training steps before retrying.`;
        if (counts?.timeout === errors && errors > 0)
            return "Inference stayed off. Evaluation requests timed out. Check the endpoint before retraining.";
        if (errors > 0)
            return `Inference stayed off. ${errors} ${errors === 1 ? "test returned an error" : "tests returned errors"}. Check Activity before retraining.`;
        const minimum = result?.raw_orders?.min_score ?? result?.min_score;
        if (result && result.total > 0 && minimum != null)
            return `Inference stayed off. The required score is ${Number((minimum * 100).toFixed(2))}%. Review the evaluation before retraining.`;
    }
    if (
        phase === "queued" &&
        run.prewarm_at &&
        run.ready_at &&
        !run.stop_requested
    )
        return `GPU start · ${new Date(run.prewarm_at * 1000).toLocaleString()} · First request target · ${new Date(run.ready_at * 1000).toLocaleString()}`;
    if (run.serving_from && phase === "staging" && !run.stop_requested)
        return "Checking saved weights and data permissions.";
    if (run.stop_requested && managedActive(run))
        return "Stop requested. Waiting for worker cleanup; compute holds remain until charges are confirmed.";
    if (blockedRequests(run))
        return run.request_state === "busy"
            ? "Wait for an active request to finish."
            : "New requests are blocked. Compute charges may continue until cleanup finishes.";
    const provider = run.progress?.provider_status ?? "";
    if (
        (phase === "training" || phase === "candidate") &&
        Object.hasOwn(providerMessages, provider)
    )
        return providerMessages[provider];
    return Object.hasOwn(phaseMessages, phase)
        ? phaseMessages[phase]
        : "Check the recorded activity.";
}

/** Whether the run serves requests now. */
export function managedServing(run: Partial<ManagedRun>): boolean {
    return (
        run.phase === "serving" && !run.stop_requested && !blockedRequests(run)
    );
}

/**
 * Whether the stopped run's saved weights can be served again: a training run, not a
 * session, whose evaluation passed, with chat weights, on a connected worker that supports restart.
 */
export function canServeManagedRun(
    run: Partial<ManagedRun>,
    catalog: ManagedCatalog | null,
): boolean {
    const progress = run.progress;
    return Boolean(
        !run.serving_from &&
        run.phase === "stopped" &&
        progress?.evaluation?.gate_passed &&
        progress.artifact?.kind === "causal-lm" &&
        supportsSavedServing(catalog),
    );
}

/** The loaded, active inference session of a run that can be served again. */
export function managedServingSession(
    run: Partial<ManagedRun>,
    managed: ManagedState,
): ManagedRun | null {
    if (!canServeManagedRun(run, managed.catalog)) return null;
    return (
        managed.items.find(
            (x) => x.serving_from === run.id && managedActive(x),
        ) ?? null
    );
}

/** The actions a run's detail offers. */
export interface ManagedRunActions {
    /** "View session": the active session serving these weights, which replaces "Start inference". */
    session: ManagedRun | null;
    /** "Try model" on the training run: its session serves now and its lease has not ended. */
    warm: ManagedRun | null;
    /** "Start inference". */
    serve: boolean;
    /** Refresh accounting for a stopped model without quoting or launching. */
    recheckBudget: boolean;
    /** "Try model", while the run is serving. */
    tryModel: boolean;
    /** "Model files", once weights are exported. */
    files: boolean;
    /** "Stop run", while the run is active. */
    stop: boolean;
    /** A stop was requested: show "Stopping…" disabled. */
    stopping: boolean;
}

/** Whether the session serves requests now and its lease has not ended at `now`. */
export function managedSessionWarm(
    session: Partial<ManagedRun> | null,
    now = Date.now(),
): boolean {
    return Boolean(
        session &&
        managedServing(session) &&
        Number(session.progress?.lease_expires_at) * 1000 > now,
    );
}

export function managedRunActions(
    run: Partial<ManagedRun>,
    managed: ManagedState,
    now = Date.now(),
): ManagedRunActions {
    const session = managedServingSession(run, managed);
    const canRestart = !session && canServeManagedRun(run, managed.catalog);
    const blocked = !!managed.catalog?.inference_budget_unavailable;
    return {
        session,
        warm: managedSessionWarm(session, now) ? session : null,
        serve: canRestart && !blocked,
        recheckBudget: canRestart && blocked,
        tryModel: managedServing(run),
        files: Boolean(run.progress?.artifact),
        stop: managedActive(run),
        stopping: Boolean(run.stop_requested),
    };
}

export interface ManagedStage {
    label: "Training" | "Weights" | "Evaluation" | "Inference";
    value: string;
    done: boolean;
}

/**
 * Training, weights, evaluation and inference progress. A session reuses its weights.
 * `warm` marks a training run whose inference session serves its weights now.
 */
export function managedStages(
    run: Partial<ManagedRun>,
    warm = false,
): ManagedStage[] {
    const p: ManagedProgress = run.progress ?? {};
    const t = p.training;
    const ev = p.evaluation;
    const reported = p.training_metrics?.steps;
    const serving = managedServing(run) || warm;
    const ended = !managedActive(run);
    const missing = ended ? "No result" : "Awaiting result";
    return [
        {
            label: "Training",
            value: run.evaluation_only
                ? "Skipped"
                : run.serving_from
                  ? "Reused"
                  : t
                    ? `${t.steps} steps`
                    : Number.isInteger(reported)
                      ? `${reported} steps reported`
                      : missing,
            done: Boolean(t || run.serving_from),
        },
        {
            label: "Weights",
            value: p.artifact
                ? "Verified"
                : run.serving_from
                  ? ended
                      ? "Unverified"
                      : "Checking"
                  : ended
                    ? "No export"
                    : "Awaiting export",
            done: Boolean(p.artifact),
        },
        {
            label: "Evaluation",
            value: ev
                ? `${ev.passed} / ${ev.total} passed`
                : run.request?.recipe?.method === "reward"
                  ? "Not a chat model"
                  : missing,
            done: Boolean(ev?.gate_passed),
        },
        {
            label: "Inference",
            value: serving
                ? "Serving"
                : blockedRequests(run)
                  ? "Blocked"
                  : "Not serving",
            done: serving,
        },
    ];
}

/** "45s" under a minute, else "5m 09s". Negative durations count as zero. */
export function sessionDuration(seconds: number): string {
    const s = Math.max(0, Math.round(seconds));
    return s < 60
        ? `${s}s`
        : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

const timedPhases = new Set([
    "queued",
    "staging",
    "candidate",
    "evaluating",
    "serving",
]);

/**
 * An active inference session's timing at `now`: GPU startup once serving, the time
 * elapsed before that, the time left on its lease and its serving rate. Empty for a
 * training run or a stopping or finished session.
 */
export function sessionTiming(
    run: Partial<ManagedRun>,
    now = Date.now(),
): [string, string][] {
    if (
        run.stop_requested ||
        !run.serving_from ||
        !timedPhases.has(run.phase ?? "")
    )
        return [];
    const p = run.progress ?? {};
    const started = Date.parse(run.created_at ?? "");
    const expires = Number(p.lease_expires_at) * 1000;
    const current = run.phase === "serving";
    const entries: [string, string][] = [];
    if (current && p.endpoint_startup_ms)
        entries.push([
            "GPU startup",
            sessionDuration(p.endpoint_startup_ms / 1000),
        ]);
    if (!current && Number.isFinite(started))
        entries.push(["Elapsed", sessionDuration((now - started) / 1000)]);
    if (expires)
        entries.push(["Time left", sessionDuration((expires - now) / 1000)]);
    const rate = run.compute_estimates?.serving?.hourly_usd;
    if (rate) entries.push(["Serving rate", `${managedMoney(rate)}/h`]);
    return entries;
}

/**
 * "Serving performance": endpoint startup, worker initialization, model loading, peak
 * GPU memory and the concurrent request limit, each only when reported. `note` explains
 * that the startup includes the worker's parts when both are shown.
 */
export function managedPerformance(progress: ManagedProgress): {
    entries: [string, string][];
    note: string;
} {
    const worker = progress.evaluation?.worker_metrics;
    const entries: [string, string][] = [];
    for (const [label, value] of [
        ["AWS endpoint startup", progress.endpoint_startup_ms],
        ["Worker initialization", worker?.runtime_load_ms],
        ["Loading model files", worker?.weights_load_ms],
    ] as const) {
        if (Number.isSafeInteger(value) && (value as number) > 0)
            entries.push([label, `${((value as number) / 1000).toFixed(2)} s`]);
    }
    const peak = worker?.peak_allocated_bytes;
    if (Number.isSafeInteger(peak) && (peak as number) > 0)
        entries.push([
            "Peak PyTorch GPU memory",
            `${((peak as number) / 2 ** 30).toFixed(2)} GiB`,
        ]);
    const concurrency = progress.endpoint?.max_concurrency;
    if (typeof concurrency === "number" && concurrency > 1)
        entries.push(["Concurrent request limit", String(concurrency)]);
    return {
        entries,
        note:
            progress.endpoint_startup_ms && worker?.runtime_load_ms
                ? "Endpoint startup includes worker initialization and model loading."
                : "",
    };
}

/** "Training · ml.g5.xlarge · $1.2/h · $0.4 est." for each usage-based estimate. */
export function managedComputeEstimates(run: Partial<ManagedRun>): string[] {
    return Object.entries(run.compute_estimates ?? {}).map(([stage, usage]) => {
        const resource = [labelStatus(stage), usage.instance].filter(Boolean);
        if (
            typeof usage.seconds === "number" &&
            Number.isFinite(usage.seconds) &&
            usage.seconds >= 0
        )
            resource.push(
                usage.seconds.toLocaleString("en-US", {
                    maximumFractionDigits: 3,
                }) + " s",
            );
        if (!usage.hourly_usd)
            return [...resource, "Rate unavailable"].join(" · ");
        resource.push(managedMoney(usage.hourly_usd) + "/h");
        if (usage.estimated_usd != null)
            resource.push(managedMoney(usage.estimated_usd) + " est.");
        return resource.join(" · ");
    });
}

/** One recorded activity entry of a run, newest first. */
export interface ManagedActivity {
    label: string;
    at: string;
}

/** The latest 30 activity entries, newest first, without metric reports. */
export function managedActivity(events: unknown): ManagedActivity[] {
    if (!Array.isArray(events))
        throw new Error("Activity could not be loaded.");
    return (
        events as {
            actor?: string;
            action?: string;
            at?: string;
            detail?: { phase?: string } | null;
        }[]
    )
        .filter((e) => e.actor !== "training-metrics")
        .slice(-30)
        .reverse()
        .map((e) => ({
            label: labelStatus(e.detail?.phase || e.action),
            at: timestamp(e.at),
        }));
}

/** Positions refer to the original held-out file, before GPU batch ordering. */
export function syntheticTestRows(ev: ManagedEvaluationResult) {
    const rows = ev.synthetic_test_rows;
    const { total, passed, errors } = ev;
    if (
        !rows ||
        !Number.isInteger(total) ||
        total > 1000 ||
        !Number.isInteger(passed) ||
        passed < 0 ||
        passed >= total ||
        !Array.isArray(rows.errors) ||
        !Array.isArray(rows.incorrect) ||
        rows.errors.length !== errors ||
        rows.incorrect.length !== total - passed - errors
    )
        return;
    const seen = new Set<number>();
    for (const group of [rows.incorrect, rows.errors]) {
        let prev = 0;
        for (const n of group) {
            if (!Number.isInteger(n) || n <= prev || n > total || seen.has(n))
                return;
            seen.add(n);
            prev = n;
        }
    }
    return rows;
}

/** Refuse partial reports and mismatches with the graded split before export. */
export function checkedEvaluationCases(
    rows: EvaluationCase[] | undefined,
    ev: ManagedEvaluationResult,
) {
    if (
        !Array.isArray(rows) ||
        rows.length < 1 ||
        rows.length > 1000 ||
        rows.length !== ev.total
    )
        return;
    const missed = syntheticTestRows(ev);
    if (
        !missed &&
        (ev.passed !== ev.total ||
            ev.errors !== 0 ||
            ev.synthetic_test_rows != null)
    )
        return;
    const wrong = new Set(missed?.incorrect);
    const errors = new Set(missed?.errors);
    const width = ev.batch_size ?? 1;
    if (!Number.isInteger(width) || width < 1 || width > 32) return;
    const count = Math.ceil(ev.total / width);
    if (ev.batches !== undefined && count !== ev.batches) return;
    const batches = new Map<number, { first: EvaluationCase; size: number }>();
    for (const [i, row] of rows.entries()) {
        const n = i + 1;
        if (
            !row ||
            row.row !== n ||
            row.result !==
                (errors.has(n)
                    ? "error"
                    : wrong.has(n)
                      ? "incorrect"
                      : "correct") ||
            !Number.isInteger(row.batch) ||
            row.batch < 1 ||
            row.batch > count ||
            !Number.isFinite(row.latency_ms) ||
            row.latency_ms < 0 ||
            row.latency_ms > 86400000 ||
            (row.estimated_call_usd !== null &&
                (typeof row.estimated_call_usd !== "string" ||
                    !/^[0-9]{1,16}\.[0-9]{12}$/.test(row.estimated_call_usd)))
        )
            return;
        const group = batches.get(row.batch) ?? { first: row, size: 0 };
        if (
            group.first.latency_ms !== row.latency_ms ||
            group.first.estimated_call_usd !== row.estimated_call_usd ||
            ++group.size > Math.min(width, ev.total - (row.batch - 1) * width)
        )
            return;
        batches.set(row.batch, group);
    }
    return rows;
}

/** Score, threshold, metric, cases, and evaluation batches and time when recorded. */
export function managedEvaluationRows(
    ev: ManagedEvaluationResult,
): [string, string][] {
    const percent = (value: unknown) => `${(Number(value) * 100).toFixed(1)}%`;
    return [
        ["Score", percent(ev.score)],
        ["Required", percent(ev.raw_orders?.min_score ?? ev.min_score)],
        ["Metric", labelStatus(ev.metric)],
        ["Cases / errors", `${ev.total} / ${ev.errors}`],
        ...failureRows(ev),
        ...(ev.raw_orders
            ? ([
                  [
                      "Raw orders checked",
                      String(ev.raw_orders.checked) +
                          " / " +
                          ev.raw_orders.total,
                  ],
                  ["Unsafe shipments", String(ev.raw_orders.false_release)],
                  ["Missed shipments", String(ev.raw_orders.missed_ship)],
                  ["Invalid order answers", String(ev.raw_orders.invalid)],
              ] as [string, string][])
            : []),
        ...(ev.execution_contract?.engine === "harbor"
            ? ([
                  [
                      "Harbor " + ev.execution_contract.version,
                      `${ev.passed} / ${ev.total} tasks passed`,
                  ],
                  ["Model calls", String(ev.model_requests)],
              ] as [string, string][])
            : []),
        ...(ev.batch_size
            ? ([
                  [
                      "Evaluation batches",
                      `${ev.batches} · up to ${ev.batch_size} cases each`,
                  ],
              ] as [string, string][])
            : []),
        ...(ev.latency_ms
            ? ([
                  [
                      (ev.batch_size && ev.batch_size > 1
                          ? "Batch latency"
                          : "Latency") + " · p50 / p95",
                      `${ev.latency_ms.p50} / ${ev.latency_ms.p95} ms`,
                  ],
              ] as [string, string][])
            : []),
        ...(ev.evaluation_elapsed_ms !== undefined
            ? ([
                  [
                      "Evaluation time",
                      `${(ev.evaluation_elapsed_ms / 1000).toFixed(2)} s`,
                  ],
              ] as [string, string][])
            : []),
    ];
}

/** "80 optimizer steps · Loss 0.1235 · …" once training finished, else empty. */
export function managedTrainingSummary(run: Partial<ManagedRun>): string {
    const t = run.progress?.training;
    if (!t) return "";
    const w = t.workflow_counts;
    if (w)
        return `${w.supervised_steps} supervised steps · ${w.rollouts} rollouts · ${w.policy_updates} policy updates`;
    return (
        `${t.steps} optimizer steps · Loss ${Number(t.training_loss).toPrecision(4)}` +
        (t.learning_kind ? ` · ${labelStatus(t.learning_kind)}` : "")
    );
}

/** When serving ends and the request allowance, only while the run is serving. */
export function managedLeaseNotice(run: Partial<ManagedRun>): string {
    const lease = run.progress?.lease_expires_at;
    if (run.phase !== "serving" || run.stop_requested || !lease) return "";
    return `Serving ends ${timestamp(lease * 1000)}. Request allowance: ${run.request?.serving_requests}.`;
}

/** The detail title: the run name, or a fallback until the run loads. */
export function managedRunTitle(run: Partial<ManagedRun>): string {
    return recordName(
        run.request?.name,
        run.serving_from ? "Inference session" : "Training run",
    );
}

/** The detail label: base model and method, such as "tiny · Inference session". */
export function managedRunLabel(run: Partial<ManagedRun>): string {
    return (
        [run.request?.model, managedMethodLabel(run)]
            .filter(Boolean)
            .join(" · ") || "Training run"
    );
}

/** The detail that shows `run`, with its key "managed-run:<id>". */
export function managedRunDetail(
    run: { id: string } & Partial<ManagedRun>,
): Detail {
    return {
        key: `managed-run:${run.id}`,
        title: managedRunTitle(run),
        label: managedRunLabel(run),
        view: "managed-run",
        params: { id: run.id },
    };
}

const statusOf = (error: unknown): number | undefined => {
    const status = (error as { status?: unknown } | null)?.status;
    return typeof status === "number" ? status : undefined;
};

const changedProfile =
    "Compute settings changed. Refresh Studio and review the run again.";

/** A catalog refresh must never silently replace the reviewed model snapshot. */
export function trainingProfile(
    catalog: ManagedCatalog | null,
    quote?: { profile_sha256?: string; customer_compute?: CustomerCompute },
): string | undefined {
    const pin = catalog?.compute?.profile_sha256;
    if (
        !sameOwner(catalog, quote) ||
        (pin !== undefined &&
            (typeof pin !== "string" || !/^[a-f0-9]{64}$/.test(pin))) ||
        (quote && pin !== quote.profile_sha256)
    )
        throw new Error(changedProfile);
    return pin;
}

function confirmSubmission(
    studio: Studio,
    pending: ManagedPending,
    run: ManagedRun | null,
) {
    if (!currentSubmission(studio, pending)) return null;
    if (run?.id !== runIdentity(pending.id))
        throw new Error("Run identity was not confirmed.");
    upsertManagedRun(studio.managed, run);
    studio.managed.pending = null;
    if (run.request?.weights_from && !run.serving_from) {
        const inventory = studio.modelInventory;
        if (!inventory.awaiting.includes(run.id))
            inventory.awaiting.push(run.id);
    }
    return run;
}

function currentSubmission(studio: Studio, pending: ManagedPending) {
    return (
        studio.connected &&
        studio.epoch === pending.epoch &&
        studio.managed.pending === pending
    );
}

function waitForGateway(pending: ManagedPending, error: unknown): boolean {
    if (!(error instanceof ApiError) || error.retryAfterMs === undefined)
        return false;
    if (error.retryAfterMs === null) return true; // No automatic probe for an unusable hint.
    if (!error.retryAfterMs) return false;
    pending.retryAt = Date.now() + error.retryAfterMs;
    return true;
}

function checkWait(pending: ManagedPending) {
    if (pending.retryAt && pending.retryAt > Date.now())
        throw new Error(
            "Wait for Studio to reconnect before checking this run.",
        );
    delete pending.retryAt;
}

/** Read only the client-selected run. A missing reply is never permission to start again. */
async function lookupSubmission(studio: Studio, pending: ManagedPending) {
    let run: ManagedRun | null;
    try {
        run = await studio.api<ManagedRun | null>(
            "/v1/managed-runs/" + encodeURIComponent(pending.id),
            pending.operation === "checking" ? {} : { timeoutMs: 5000 },
        );
    } catch (error) {
        if (!currentSubmission(studio, pending)) return null;
        waitForGateway(pending, error);
        throw new Error(
            statusOf(error) === 404
                ? "No run is recorded yet. Retry the same request to keep its ID and avoid a duplicate."
                : "Could not confirm this run. Keep its ID and check again.",
            { cause: error },
        );
    }
    return confirmSubmission(studio, pending, run);
}

async function send(
    studio: Studio,
    retry: boolean,
    body?: ManagedSubmission,
    path = "/v1/managed-runs",
    profile?: string,
    workflow?: string,
): Promise<ManagedRun | null> {
    if (!studio.connected || (studio.managed.pending && !retry))
        throw new Error("Check the previous submission first.");
    if (!retry && body) {
        studio.managed.pending = {
            id: body.id,
            body: JSON.stringify(body),
            path,
            epoch: studio.epoch,
            profile,
            workflow,
        };
    }
    // Read back the reactive object so late responses cannot clear a newer submission.
    const pending = studio.managed.pending;
    if (!pending || pending.epoch !== studio.epoch || pending.operation)
        throw new Error("Check the previous submission first.");
    checkWait(pending);
    pending.operation = retry ? "retrying" : "submitting";
    try {
        const run = await studio.api<ManagedRun | null>(pending.path, {
            method: "POST",
            body: pending.body,
            ...(pending.profile || pending.workflow
                ? {
                      headers: {
                          ...(pending.profile
                              ? { "X-Faraday-Profile-SHA256": pending.profile }
                              : {}),
                          ...(pending.workflow
                              ? {
                                    "X-Faraday-Workflow-SHA256":
                                        pending.workflow,
                                }
                              : {}),
                      },
                  }
                : {}),
        });
        return confirmSubmission(studio, pending, run);
    } catch (error) {
        if (!currentSubmission(studio, pending)) return null;
        // A rejected first submission can be edited. An uncertain attempt keeps its
        // exact serialized body, even when a later retry is rejected.
        const status = statusOf(error);
        const refused =
            status === 503 && error instanceof ApiError && error.notAccepted;
        if (
            !retry &&
            (refused ||
                (status !== undefined &&
                    status >= 400 &&
                    status < 500 &&
                    status !== 408))
        ) {
            studio.managed.pending = null;
            throw error;
        }
        // Do not immediately probe a restarting gateway. A declined retry tells
        // us nothing about the first write, which may still have a saved receipt.
        if (waitForGateway(pending, error)) return null;
        // The worker can have accepted the write even if the reply never reached us.
        // Make one bounded GET. Keep the exact reviewed request if the read also fails.
        try {
            return await lookupSubmission(studio, pending);
        } catch {
            return null;
        }
    } finally {
        delete pending.operation;
    }
}

/**
 * Keep the original request until a reply or one read by run ID confirms it.
 * An uncertain outcome returns null and blocks a new submission. Only the user can
 * retry the write. A definitive first rejection (4xx except 408, or an explicit 503 refusal) clears the request.
 */
export function submitManagedRun(
    studio: Studio,
    body: ManagedSubmission,
    path = "/v1/managed-runs",
    profile?: string,
    workflow?: string,
): Promise<ManagedRun | null> {
    // Saved-model serving uses its own server-verified quote digest.
    if (
        !path.endsWith("/serve") &&
        !path.endsWith("/recheck") &&
        profile !== trainingProfile(studio.managed.catalog)
    )
        return Promise.reject(new Error(changedProfile));
    if (workflow !== undefined && !/^[a-f0-9]{64}$/.test(workflow))
        return Promise.reject(new Error("Review the workflow again."));
    return send(studio, false, body, path, profile, workflow);
}

/**
 * Sends the pending submission again, with the same body, run ID and path. Resolves to
 * the run, or to null while the outcome is still uncertain; the request then stays
 * pending, even when the server rejects the retry.
 */
export function retryManagedRun(studio: Studio): Promise<ManagedRun | null> {
    return send(studio, true);
}

/**
 * Checks whether the pending submission created its run. When it did, clears it and
 * opens the run's detail. Rejects with what to do next when the run is not confirmed.
 */
export async function recoverManagedRun(
    studio: Studio,
): Promise<ManagedRun | null> {
    const pending = studio.managed.pending;
    if (!pending || pending.operation || !currentSubmission(studio, pending))
        return null;
    checkWait(pending);
    pending.operation = "checking";
    try {
        const run = await lookupSubmission(studio, pending);
        if (run && studio.connected && pending.epoch === studio.epoch)
            studio.openDetail(managedRunDetail(run));
        return run;
    } finally {
        delete pending.operation;
    }
}

/** Asks the run to stop and loads the stopping run. Null when the connection changed. */
export async function stopManagedRun(
    studio: Studio,
    id: string,
): Promise<ManagedRun | null> {
    const epoch = studio.epoch;
    const reply = await studio.post<ManagedRun>(
        `/v1/managed-runs/${encodeURIComponent(id)}/stop`,
    );
    if (epoch !== studio.epoch || !studio.connected) return null;
    const run = runForId(reply, id);
    upsertManagedRun(studio.managed, run);
    return run;
}

/** Milliseconds before the first poll of managed runs, then between polls. */
export const managedPollDelays = { first: 2500, next: 3000 } as const;

// Stopping a previous view must not cancel the poll that replaced it.
const pollOwners = new WeakMap<Studio, object>();

const hidden = () =>
    typeof document !== "undefined" && document.visibilityState === "hidden";

type ReportUpdate = (message: string, paused: boolean) => void;

function startManagedPoll(
    studio: Studio,
    scope: "detail" | "page",
    report: ReportUpdate,
    updates: RunUpdates,
    step: (tick: PollTick) => Promise<void>,
    immediate = false,
): () => void {
    const epoch = studio.epoch;
    const owner = {};
    pollOwners.set(studio, owner);
    const current = () => studio.connected && epoch === studio.epoch;
    if (updates.paused) {
        stopManagedPolling(studio);
        report(updates.message, true);
        return () => {};
    }
    studio.polls.start(managedPoll, {
        scope,
        delay:
            updates.remaining ||
            (immediate ? "immediate" : managedPollDelays.first),
        run: async (tick) => {
            if (!current()) return null;
            if (hidden()) return managedPollDelays.next;
            try {
                await step(tick);
                if (!tick.active || !current()) return null;
                updates.reset();
                report("", false);
                return managedPollDelays.next;
            } catch (error) {
                if (!tick.active || !current()) return null;
                const next = updates.interrupted(error);
                report(updates.message, updates.paused);
                return next;
            }
        },
    });
    return () => {
        if (pollOwners.get(studio) === owner) stopManagedPolling(studio);
    };
}

/** Keep the previous complete list and catalog throughout a failed refresh. */
export function startManagedListPolling(
    studio: Studio,
    report: ReportUpdate,
    updates = studio.managed.listUpdates,
): () => void {
    const epoch = studio.epoch;
    return startManagedPoll(studio, "page", report, updates, async (tick) => {
        const next = await readManagedState(studio, false, tick.signal);
        if (tick.active && epoch === studio.epoch && studio.connected)
            Object.assign(studio.managed, next);
    });
}

/** The first detail read and later status reads share one retry and cancellation policy. */
export function startManagedRunPolling(
    studio: Studio,
    id: string,
    report: ReportUpdate,
    onRun: (run: CheckedManagedRun) => unknown = () => {},
    updates = new RunUpdates(),
    immediate = false,
): () => void {
    return startManagedPoll(
        studio,
        "detail",
        report,
        updates,
        async (tick) => {
            const run = await loadManagedRun(
                studio,
                id,
                undefined,
                tick.signal,
            );
            if (tick.active && run) await onRun(run);
        },
        immediate,
    );
}

/** A closed dialog, a pending form, or another connection invalidates the response. */
export async function loadManagedRun(
    studio: Studio,
    id: string,
    detailKey = `managed-run:${id}`,
    signal?: AbortSignal,
): Promise<CheckedManagedRun | null> {
    const epoch = studio.epoch;
    const reply = await studio.api(
        `/v1/managed-runs/${encodeURIComponent(id)}?include_cases=true`,
        { signal },
    );
    if (
        signal?.aborted ||
        epoch !== studio.epoch ||
        !studio.connected ||
        studio.detail?.key !== detailKey
    )
        return null;
    const run = runForId(reply, id);
    if (!upsertManagedRun(studio.managed, run)) return null;
    studio.retitleDetail(detailKey, managedRunTitle(run), managedRunLabel(run));
    return run;
}

/** Reads the run's recorded activity. Null when the connection or open detail changed. */
export async function loadManagedActivity(
    studio: Studio,
    id: string,
): Promise<ManagedActivity[] | null> {
    const epoch = studio.epoch;
    const key = studio.detail?.key;
    const events = await studio.api(
        `/v1/managed-runs/${encodeURIComponent(id)}/events`,
    );
    if (epoch !== studio.epoch || studio.detail?.key !== key) return null;
    return managedActivity(events);
}

/**
 * Sends the pending submission again and opens its run once confirmed. Otherwise says
 * the outcome is still unconfirmed.
 */
export async function retryPendingManagedRun(
    studio: Studio,
): Promise<ManagedRun | null> {
    const epoch = studio.epoch;
    const run = await retryManagedRun(studio);
    if (!studio.connected || studio.epoch !== epoch) return null;
    if (run) studio.openDetail(managedRunDetail(run));
    else
        studio.notify(
            "The outcome is still unconfirmed. Check status before starting another run.",
            true,
        );
    return run;
}

// Company links open Budgets before any runs are loaded. Read only the
// reviewed catalog and never overwrite a newer connection or training refresh.
export async function refreshBudgetCatalog(
    studio: Studio,
    signal?: AbortSignal,
    mode: "refresh" | "upload" = "refresh",
) {
    const { epoch, managed, workspaceId } = studio;
    const role = studio.workspace?.workspace_role;
    const previous = managed.catalog;
    const current = () =>
        !signal?.aborted &&
        studio.connected &&
        epoch === studio.epoch &&
        workspaceId === studio.workspaceId &&
        role === studio.workspace?.workspace_role &&
        managed === studio.managed &&
        previous === managed.catalog;
    try {
        const catalog = await studio.api<ManagedCatalog>(
            "/v1/managed-runs/catalog",
            { signal },
        );
        if (!current()) return;
        if (!catalog || !Array.isArray(catalog.models))
            throw new Error("Invalid training catalog.");
        if (mode === "upload") {
            // A balance refresh must never retarget a draft or turn setup into a launch.
            if (
                !previous ||
                !trainingProfile(previous, {
                    profile_sha256: catalog.compute?.profile_sha256,
                    customer_compute: catalog.customer_compute,
                }) ||
                previous.execution !== catalog.execution ||
                previous.project !== catalog.project ||
                previous.customer_setup_only !== catalog.customer_setup_only ||
                previous.available !== catalog.available ||
                previous.minimum_text_compute_usd !==
                    catalog.minimum_text_compute_usd ||
                previous.pinned_text_minimum?.instance_type !==
                    catalog.pinned_text_minimum?.instance_type ||
                previous.pinned_text_minimum?.minimum_text_compute_usd !==
                    catalog.pinned_text_minimum?.minimum_text_compute_usd ||
                (previous.minimum_text_compute_usd !== undefined &&
                    !computeAmount(catalog.compute_allowance?.available_usd)) ||
                (previous.minimum_text_budget_blocks !== undefined &&
                    catalog.minimum_text_budget_blocks === undefined)
            ) {
                throw new Error(changedProfile);
            }
        }
        managed.catalog = catalog;
    } catch (error) {
        if (!current()) return;
        if (mode === "upload") {
            throw new Error(
                "Couldn’t verify the budget for this profile. Your draft is unchanged. Check the connection and try again.",
                { cause: error },
            );
        }
        // Preserve the upload during an uncertain first setup. A missing
        // budget already prevents a quote and cannot authorize new work.
        if (previous?.customer_budget?.status !== "missing")
            managed.catalog = null;
        throw error;
    }
}

/** Reads the run list and catalog again. Does nothing when the connection changed. */
export async function refreshManagedRuns(studio: Studio): Promise<void> {
    const updates = studio.managed.listUpdates;
    if (updates.remaining) throw new Error(updates.message);
    const epoch = studio.epoch;
    const next = await readManagedState(studio);
    if (epoch !== studio.epoch || !studio.connected) return;
    Object.assign(studio.managed, next);
}

/** Refresh compute and its data policy together without replacing paged datasets or open forms. */
export async function refreshComputeProfile(
    studio: Studio,
    mode: "profile" | "upload" = "profile",
) {
    const { epoch, workspace, workspaceId, managed } = studio;
    if (!workspace || !studio.connected) return false;
    const { tenant, workspace_role: role } = workspace;
    const previous = managed.catalog;
    const next = await readManagedState(studio, true);
    if (
        epoch !== studio.epoch ||
        !studio.connected ||
        workspaceId !== studio.workspaceId
    )
        return false;
    const catalog = next.catalog;
    const policy = catalog?.workspace_policy;
    if (
        managed !== studio.managed ||
        previous !== managed.catalog ||
        workspace !== studio.workspace ||
        role !== workspace.workspace_role ||
        !policy ||
        !tenant ||
        tenant !== workspace.tenant ||
        policy.tenant !== tenant ||
        (workspaceId !== "home" && workspaceId !== tenant) ||
        !role ||
        policy.workspace_role !== role ||
        typeof policy.synthetic_only !== "boolean" ||
        typeof policy.eval_suites !== "boolean" ||
        !sameOwner(catalog) ||
        (catalog?.customer_compute &&
            (policy.eval_suites ||
                catalog.customer_compute.workspace !== workspaceId ||
                (!policy.synthetic_only &&
                    (catalog.synthetic_only !== false ||
                        catalog.customer_uploads !== true))))
    )
        throw new Error(
            "Couldn’t confirm upload permissions. Refresh the workspace and try again.",
        );
    // The setup panel can discover a new account. An open file must stay
    // pinned to the operator, project and profile the user originally chose.
    if (
        mode === "upload" &&
        (!previous?.customer_compute ||
            !catalog?.customer_compute ||
            catalog.project !== previous.project ||
            !trainingProfile(previous, {
                customer_compute: catalog.customer_compute,
                profile_sha256: catalog.compute?.profile_sha256,
            }))
    )
        throw new Error(changedProfile);
    workspace.synthetic_only = policy.synthetic_only;
    workspace.eval_suites = policy.eval_suites;
    Object.assign(managed, next);
    return true;
}
