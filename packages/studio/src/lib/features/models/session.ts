import type { StatusTone } from "#lib/format/index.ts";
import { recipeLabel } from "#lib/features/training/managed.ts";
import type { ManagedCatalog } from "#lib/features/training/types.ts";
import {
    canServeTrainedModel,
    modelServingLabel,
    trainedModelReady,
} from "./status.ts";
import type { TrainedModel } from "./types.ts";

/**
 * Where a model sorts on the Models page: 0 ready for requests, 1 with a session
 * starting, 2 without a session, 3 when source access is blocked.
 */
export function modelSessionRank(
    model: TrainedModel,
    now = Date.now(),
): 0 | 1 | 2 | 3 {
    if (!model.access.allowed) return 3;
    if (trainedModelReady(model, now)) return 0;
    return model.serving_session || model.serving.session_id ? 1 : 2;
}

/**
 * The page's models with usable capacity first. The order within a rank stays as the
 * server sent it, and the loaded pages and cursor are unchanged.
 */
export function sortModelsBySession(
    items: readonly TrainedModel[],
    now = Date.now(),
): TrainedModel[] {
    return items
        .map((model, index) => ({
            model,
            index,
            rank: modelSessionRank(model, now),
        }))
        .sort((a, b) => a.rank - b.rank || a.index - b.index)
        .map(({ model }) => model);
}

const sessionPhases: Readonly<Record<string, string>> = {
    queued: "Queued",
    staging: "Checking weights",
    candidate: "Starting GPU",
    evaluating: "Evaluating",
};

export interface ModelSessionStatus {
    label: string;
    tone: StatusTone;
    /** Such as "21 left · ends 14:05" or "First startup · 264s". */
    detail: string;
}

export function warmCost(session: TrainedModel["serving"]): string {
    const rate = Number(session.hourly_usd);
    return Number.isFinite(rate) && rate > 0
        ? `$${(rate / 60).toFixed(3)}/min`
        : "";
}

/** The model's inference status as the Models page and model detail show it. */
export function modelSessionStatus(
    model: TrainedModel,
    catalog: ManagedCatalog | null,
    now = Date.now(),
): ModelSessionStatus {
    const s = model.serving;
    if (!model.access.allowed)
        return { label: "Access blocked", tone: "bad", detail: "" };
    if (modelSessionRank(model, now) === 0) {
        const detail: string[] = [];
        const left = s.funded_requests ?? s.requests_remaining;
        if (Number.isInteger(left)) detail.push(`${left} left`);
        const rate = warmCost(s);
        if (rate) detail.push(rate);
        if (
            s.idle_expires_at &&
            (!s.expires_at || s.idle_expires_at < s.expires_at)
        )
            detail.push(
                `idle stop in ${Math.ceil(s.idle_expires_at - now / 1000)}s`,
            );
        else if (s.expires_at)
            detail.push(
                `ends ${new Date(s.expires_at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`,
            );
        return { label: "Ready", tone: "good", detail: detail.join(" · ") };
    }
    const phase = s.session_phase ?? "";
    if (phase === "serving" && s.session_id && !s.available) {
        const rate = warmCost(s);
        return {
            label: modelServingLabel(model),
            tone: "warn",
            detail: [rate, "Compute charges may continue"]
                .filter(Boolean)
                .join(" · "),
        };
    }
    if (phase === "queued" && s.prewarm_at && s.prewarm_at * 1000 > now)
        return {
            label: "Scheduled",
            tone: "",
            detail: `GPU starts ${new Date(s.prewarm_at * 1000).toLocaleString()}`,
        };
    const label = Object.hasOwn(sessionPhases, phase)
        ? sessionPhases[phase]
        : s.available
          ? "Serving ended"
          : modelServingLabel(model);
    const startup = Number(model.original_startup_ms);
    const detail =
        canServeTrainedModel(model, catalog) && startup > 0
            ? `First startup · ${Math.ceil(startup / 1000)}s`
            : "";
    return { label, tone: "", detail };
}

/** The most prompts Studio sends in one batch, whatever the session allows. */
export const modelBatchLimit = 32;

/**
 * How many prompts one batch may send to the model's session now: up to
 * `modelBatchLimit` while it is ready, idle, takes at least two and serves its own
 * managed model name, otherwise 0.
 */
export function modelBatchSize(model: TrainedModel, now = Date.now()): number {
    const s = model.serving;
    const caps = [
        s.max_batch_size,
        s.requests_remaining,
        s.budget_requests_remaining,
    ];
    if (caps.some((v) => v != null && !Number.isSafeInteger(v))) return 0;
    const size = Math.min(
        s.max_batch_size ?? 0,
        s.requests_remaining ?? modelBatchLimit,
        s.budget_requests_remaining ?? modelBatchLimit,
        modelBatchLimit,
    );
    return modelSessionRank(model, now) === 0 &&
        size >= 2 &&
        s.in_flight === 0 &&
        s.session_id &&
        s.model === `managed-${s.session_id}`
        ? size
        : 0;
}

/**
 * The quick action of a model row: "Try model" while ready, with "Run batch" when
 * `batch` is above 0, "View session" while a session starts, "Start inference" when the
 * saved weights can be served (after a reviewed quote), otherwise "View model".
 */
export type ModelSessionAction =
    | { kind: "try"; batch: number }
    | { kind: "session"; session: string }
    | { kind: "start" }
    | { kind: "view" };

export function modelSessionAction(
    model: TrainedModel,
    catalog: ManagedCatalog | null,
    now = Date.now(),
): ModelSessionAction {
    if (modelSessionRank(model, now) === 0)
        return { kind: "try", batch: modelBatchSize(model, now) };
    const session = model.serving_session || model.serving.session_id;
    if (model.access.allowed && session) return { kind: "session", session };
    if (canServeTrainedModel(model, catalog)) return { kind: "start" };
    return { kind: "view" };
}

const methodLabels: Readonly<Record<string, string>> = {
    sft: "SFT · LoRA",
    dpo: "DPO · LoRA",
    reward: "Reward model",
    grpo: "Reward-based RL",
};

/** The training method as the model list shows it. */
export function modelMethodLabel(model: Pick<TrainedModel, "method">): string {
    const method = model.method ?? "";
    return Object.hasOwn(methodLabels, method)
        ? methodLabels[method]
        : recipeLabel(method);
}

/** Read training facts from the original run. Display names are user-editable. */
export function checkpointTraining(model?: TrainedModel) {
    if (
        !model?.metadata ||
        !model.access.allowed ||
        model.serving_from ||
        !model.method
    )
        return "";
    const rank = model.metadata.lora_rank;
    const label = modelMethodLabel(model);
    const method = rank
        ? label.endsWith("LoRA")
            ? label + " rank " + rank
            : label + " · LoRA rank " + rank
        : label;
    const {
        steps,
        max_length: tokens,
        sample_every_steps: sample,
    } = model.training ?? {};
    const valid = (n: unknown, min: number, max: number): n is number =>
        typeof n === "number" &&
        Number.isSafeInteger(n) &&
        n >= min &&
        n <= max;
    return [
        method,
        valid(steps, 1, 10000) && (steps === 1 ? "1 step" : steps + " steps"),
        valid(tokens, 16, 32768) &&
            tokens.toLocaleString() + " tokens max per example",
        valid(sample, 1, 9999) &&
            (sample === 1
                ? "sample every step"
                : "sample every " + sample + " steps"),
    ]
        .filter(Boolean)
        .join(" · ");
}

/** A capacity retry is a separate run. Never use it as the original serving gate. */
export function recoveredGrade(model: TrainedModel | undefined) {
    const id = model?.evaluation_run_id;
    return model?.access.allowed === true &&
        model.kind === "causal-lm" &&
        model.phase === "failed" &&
        !model.evaluation &&
        !model.serving_from &&
        id &&
        id !== model.id &&
        /^[a-f0-9]{32}$/.test(id)
        ? id
        : null;
}

/** "4 / 4 passed" with its tone, or why there is no evaluation. */
export function modelEvaluationLabel(
    model: Pick<TrainedModel, "evaluation" | "kind">,
): { label: string; tone: StatusTone | null } {
    const e = model.evaluation;
    if (e && typeof e.gate_passed !== "boolean")
        return { label: "Not scored", tone: null };
    if (e)
        return {
            label: `${e.passed} / ${e.total} passed`,
            tone: e.gate_passed ? "good" : "bad",
        };
    return {
        label: model.kind === "reward-model" ? "Reward model" : "Not evaluated",
        tone: null,
    };
}
