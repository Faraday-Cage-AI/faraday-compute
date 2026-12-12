import {
    filtered,
    labelStatus,
    short,
    timestamp,
    type StatusTone,
} from "#lib/format/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { Detail } from "#lib/state/types.ts";
import type {
    CheckedManagedRun,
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
    reward: "Reward model",
    grpo: "Reward-based RL · GRPO",
};

/** Whether `method` can be used for a managed run. */
export function isManagedMethod(method: unknown): method is ManagedMethod {
    return (
        typeof method === "string" && Object.hasOwn(managedMethodLabels, method)
    );
}

/** "Inference session" for a serving session, else the method's label or its name. */
export function managedMethodLabel(run: Partial<ManagedRun>): string {
    if (run.serving_from) return "Inference session";
    const method = run.request?.recipe?.method;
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

/** The run's status badge text. A serving session checks saved weights while staging. */
export function managedStatusLabel(run: Partial<ManagedRun>): string {
    if (run.stop_requested && managedActive(run)) return "Stopping";
    const phase = run.phase ?? "";
    if (phase === "staging")
        return run.serving_from ? "Checking weights" : "Preparing data";
    return Object.hasOwn(statusLabels, phase)
        ? statusLabels[phase]
        : labelStatus(run.phase);
}

export function managedStatusTone(run: Partial<ManagedRun>): StatusTone {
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

function micro(value: string | number): bigint {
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
        (micro(rate) * BigInt(seconds) + 3599n) / 3600n + micro(overhead);
    return `${amount / 1000000n}.${String(amount % 1000000n).padStart(6, "0")}`;
}

/** What the notice about an interrupted submission says, or null when none is pending. */
export function managedPendingNotice(
    managed: ManagedState,
): { title: string; message: string; hint: string } | null {
    const pending = managed.pending;
    if (!pending) return null;
    return {
        title: "Check your last submission",
        message: `The response was interrupted. Run ${short(pending.id)} may already exist.`,
        hint: "Retries keep the same run ID and choices.",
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
            status: "Compute not connected",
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

/** Runs matching the search text, the base model and the status filters together. */
export function matchingManagedRuns(
    managed: ManagedState,
    filter: string,
): ManagedRun[] {
    return filtered(
        managed.items,
        (r) =>
            `${r.request?.name ?? ""} ${r.request?.model ?? ""} ${r.id} ${r.request?.recipe?.method ?? ""}`,
        filter,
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
        filter: "all",
        model: "",
        checkedAt: null,
        pending: null,
        error: "",
    };
}

export async function readManagedState(
    studio: Studio,
): Promise<Pick<ManagedState, "catalog" | "items" | "checkedAt" | "error">> {
    const [catalog, runs] = await Promise.all([
        studio.api<ManagedCatalog | null>("/v1/managed-runs/catalog"),
        studio.api<{ items: ManagedRun[] } | null>("/v1/managed-runs"),
    ]);
    if (
        !catalog ||
        !Array.isArray(catalog.models) ||
        !Array.isArray(runs?.items)
    )
        throw new Error("Training runs could not be loaded.");
    return { catalog, items: runs.items, checkedAt: Date.now(), error: "" };
}

export function stopManagedPolling(studio: Studio): void {
    studio.polls.stop(managedPoll);
}

const providerMessages: Record<string, string> = {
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
        "The model missed the quality threshold. Weights are available; inference was not enabled.",
    artifact_ready:
        "Reward-model weights are ready. An operator can register them for reward-based RL.",
    stopped:
        "Workers stopped. Saved weights and results remain available while source permissions allow access.",
    failed: "The run could not finish. Review its activity before starting another run.",
    attention:
        "An operator needs to reconcile this run. Check its activity or stop it.",
    stopping: "Waiting for worker cleanup.",
};

/** The sentence under the run's status, explaining what happens now. */
export function managedRunMessage(run: Partial<ManagedRun>): string {
    const phase = run.phase ?? "";
    if (run.serving_from && phase === "staging" && !run.stop_requested)
        return "Checking saved weights and data permissions.";
    if (run.stop_requested && managedActive(run))
        return "Stop requested. Waiting for worker cleanup; compute holds remain until charges are confirmed.";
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
    return run.phase === "serving" && !run.stop_requested;
}

/**
 * Whether the stopped run's saved weights can be served again: a training run, not a
 * session, whose evaluation passed, with chat weights, on connected SageMaker compute.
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
        catalog?.available &&
        catalog.execution === "aws-sagemaker",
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
    /** "View session": the active session serving these weights, which replaces "Serve again". */
    session: ManagedRun | null;
    /** "Serve again". */
    serve: boolean;
    /** "Try model", while the run is serving. */
    tryModel: boolean;
    /** "Model files", once weights are exported. */
    files: boolean;
    /** "Stop run", while the run is active. */
    stop: boolean;
    /** A stop was requested: show "Stopping…" disabled. */
    stopping: boolean;
}

export function managedRunActions(
    run: Partial<ManagedRun>,
    managed: ManagedState,
): ManagedRunActions {
    const session = managedServingSession(run, managed);
    return {
        session,
        serve: !session && canServeManagedRun(run, managed.catalog),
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

/** Training, weights, evaluation and inference progress. A session reuses its weights. */
export function managedStages(run: Partial<ManagedRun>): ManagedStage[] {
    const p: ManagedProgress = run.progress ?? {};
    const t = p.training;
    const ev = p.evaluation;
    const reported = p.training_metrics?.steps;
    const serving = managedServing(run);
    return [
        {
            label: "Training",
            value: run.serving_from
                ? "Reused"
                : t
                  ? `${t.steps} steps`
                  : Number.isInteger(reported)
                    ? `${reported} steps reported`
                    : "Awaiting result",
            done: Boolean(t || run.serving_from),
        },
        {
            label: "Weights",
            value: p.artifact
                ? "Verified"
                : run.serving_from
                  ? "Checking"
                  : "Awaiting export",
            done: Boolean(p.artifact),
        },
        {
            label: "Evaluation",
            value: ev
                ? `${ev.passed} / ${ev.total} passed`
                : run.request?.recipe?.method === "reward"
                  ? "Not a chat model"
                  : "Awaiting result",
            done: Boolean(ev?.gate_passed),
        },
        {
            label: "Inference",
            value: serving ? "Serving" : "Not serving",
            done: serving,
        },
    ];
}

/** Score, threshold, metric, cases, and evaluation batches and time when recorded. */
export function managedEvaluationRows(
    ev: ManagedEvaluationResult,
): [string, string][] {
    const percent = (value: unknown) => `${(Number(value) * 100).toFixed(1)}%`;
    return [
        ["Score", percent(ev.score)],
        ["Required", percent(ev.min_score)],
        ["Metric", labelStatus(ev.metric)],
        ["Cases / errors", `${ev.total} / ${ev.errors}`],
        ...(ev.batch_size
            ? ([
                  [
                      "Evaluation batches",
                      `${ev.batches} · up to ${ev.batch_size} cases each`,
                  ],
                  [
                      "Evaluation time",
                      `${(Number(ev.evaluation_elapsed_ms) / 1000).toFixed(2)} s`,
                  ],
              ] as [string, string][])
            : []),
    ];
}

/** "80 optimizer steps · Loss 0.1235 · …" once training finished, else empty. */
export function managedTrainingSummary(run: Partial<ManagedRun>): string {
    const t = run.progress?.training;
    if (!t) return "";
    return (
        `${t.steps} optimizer steps · Loss ${Number(t.training_loss).toPrecision(4)}` +
        (t.learning_kind ? ` · ${labelStatus(t.learning_kind)}` : "")
    );
}

/** When serving ends and the request allowance, only while the run is serving. */
export function managedLeaseNotice(run: Partial<ManagedRun>): string {
    const lease = run.progress?.lease_expires_at;
    if (!managedServing(run) || !lease) return "";
    return `Serving ends ${timestamp(lease * 1000)}. Request allowance: ${run.request?.serving_requests}.`;
}

/** The detail title: the run name, or a fallback until the run loads. */
export function managedRunTitle(run: Partial<ManagedRun>): string {
    return (
        run.request?.name ||
        (run.serving_from ? "Inference session" : "Training run")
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

const runIdentity = (id: string) => id.replaceAll("-", "").toLowerCase();

async function send(
    studio: Studio,
    retry: boolean,
    body?: ManagedSubmission,
    path = "/v1/managed-runs",
): Promise<ManagedRun | null> {
    const epoch = studio.epoch;
    const pending: ManagedPending | null = retry
        ? studio.managed.pending
        : body
          ? { id: body.id, body: JSON.stringify(body), path, epoch }
          : null;
    if (
        !pending ||
        pending.epoch !== epoch ||
        (studio.managed.pending && !retry)
    )
        throw new Error("Check the previous submission first.");
    studio.managed.pending = pending;
    try {
        const run = await studio.api<ManagedRun | null>(pending.path, {
            method: "POST",
            body: pending.body,
        });
        if (epoch !== studio.epoch || !studio.connected) return null;
        if (run?.id !== runIdentity(pending.id))
            throw new Error("Run identity was not confirmed.");
        upsertManagedRun(studio.managed, run);
        studio.managed.pending = null;
        return run;
    } catch (error) {
        if (epoch !== studio.epoch) return null;
        // A rejected first submission can be edited. An uncertain attempt keeps its
        // exact serialized body, even when a later retry is rejected.
        const status = statusOf(error);
        if (
            !retry &&
            status !== undefined &&
            status >= 400 &&
            status < 500 &&
            status !== 408
        ) {
            studio.managed.pending = null;
            throw error;
        }
        return null;
    }
}

/**
 * Submits a new run or serving session to `path`, keeping its exact request as
 * `studio.managed.pending` until the response confirms the run. Resolves to the run, or
 * to null when the outcome is uncertain: the request stays pending, nothing is retried
 * automatically and another submission is refused until it is checked. Rejects, clearing
 * it, when the server refused the request (a 4xx other than 408).
 */
export function submitManagedRun(
    studio: Studio,
    body: ManagedSubmission,
    path = "/v1/managed-runs",
): Promise<ManagedRun | null> {
    return send(studio, false, body, path);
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
    const epoch = studio.epoch;
    if (!pending || pending.epoch !== epoch) return null;
    let run: ManagedRun | null;
    try {
        run = await studio.api<ManagedRun | null>(
            `/v1/managed-runs/${encodeURIComponent(pending.id)}`,
        );
    } catch (error) {
        if (epoch !== studio.epoch) return null;
        throw new Error(
            statusOf(error) === 404
                ? "No run is recorded yet. Retry the same request to keep its ID and avoid a duplicate."
                : "Could not confirm this run. Keep its ID and check again.",
            { cause: error },
        );
    }
    if (epoch !== studio.epoch || studio.managed.pending !== pending)
        return null;
    if (run?.id !== runIdentity(pending.id))
        throw new Error("Run identity was not confirmed.");
    upsertManagedRun(studio.managed, run);
    studio.managed.pending = null;
    studio.openDetail(managedRunDetail(run));
    return run;
}

/** Asks the run to stop and loads the stopping run. Null when the connection changed. */
export async function stopManagedRun(
    studio: Studio,
    id: string,
): Promise<ManagedRun | null> {
    const epoch = studio.epoch;
    const run = await studio.post<ManagedRun>(
        `/v1/managed-runs/${encodeURIComponent(id)}/stop`,
    );
    if (epoch !== studio.epoch || !studio.connected) return null;
    upsertManagedRun(studio.managed, run);
    return run;
}
