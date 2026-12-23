import { displayAccount, sameServingOwner } from "./customer-compute.ts";
import {
    FormState,
    type FieldSpec,
    type FormValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import {
    managedMoney,
    managedMicros,
    sessionDuration,
    submitManagedRun,
} from "./managed.ts";
import { get, writable } from "svelte/store";
import { ApiError } from "#lib/api/errors.ts";
import { sessionPrices } from "./session-pricing.ts";
import { componentSection } from "#lib/forms/component-section.ts";
import { studioContext } from "#lib/state/context.ts";
import { checkedFit, type RequestFit } from "./request-fit.ts";
import { openManagedRun } from "./open.ts";
import type {
    CapacityBlock,
    ManagedServeQuote,
    ManagedServeOffer,
    SavedModelMatch,
} from "./types.ts";

/** Milliseconds between a limit change and the cost estimate request. */
export const servingQuoteDelay = 250;

// Form values that are not fields: the cost text the note shows, and the limits of the
// quote that arrived, which `canSubmit` reads so the button follows the quote.
const costText = "serving_cost";
const factsText = "serving_facts";
const quotedLimits = "serving_quote";
const existingSession = "serving_existing";

/**
 * What the quote says about the saved model, such as "Training: Weights saved ·
 * Parallel requests: Up to 3 · First startup: 5m 09s".
 */
export function servingQuoteFacts(quote: ManagedServeQuote): string {
    const observed = Number(quote.original_startup_ms);
    const facts: [string, string][] = [
        ["Training", "Weights saved"],
        [
            "Parallel requests",
            Number.isInteger(quote.max_concurrency)
                ? `Up to ${quote.max_concurrency}`
                : "Unknown",
        ],
    ];
    if (quote.ready_at && quote.prewarm_at) {
        const start = quote.prewarm_at * 1000;
        return `GPU start · ${start <= Date.now() ? "Now" : new Date(start).toLocaleTimeString()} · First request target · ${new Date(quote.ready_at * 1000).toLocaleTimeString()}`;
    }
    if (observed > 0)
        facts.push(["First startup", sessionDuration(observed / 1000)]);
    return facts.map(([label, value]) => `${label}: ${value}`).join(" · ");
}

/**
 * The quote's holds for `requests` requests, warning first when the first startup took
 * at least the time limit.
 */
export function servingQuoteCost(
    quote: ManagedServeQuote,
    seconds: number,
    requests: number,
): string {
    const short = Number(quote.original_startup_ms) >= seconds * 1000;
    return (
        (quote.customer_compute
            ? displayAccount(quote.customer_compute) + " · "
            : "") +
        (short ? "This limit may expire before the model is ready. " : "") +
        `${managedMoney(quote.max_serving_usd)} compute hold · ` +
        `${managedMoney(requests * Number(quote.inference_reserve_per_request_usd))} request hold · No training charge`
    );
}

// The hard deadline already stops these sessions before an idle timer can fire.
const hardStopOnly = (seconds: unknown) =>
    typeof seconds === "number" && seconds >= 1 && seconds <= 10;

const limits = (
    values: Record<string, unknown> | ManagedServeQuote | BlockedSession,
) =>
    JSON.stringify([
        values.serving_seconds,
        values.serving_requests,
        hardStopOnly(values.serving_seconds) ? 0 : values.idle_seconds,
        Number(values.ready_at ?? 0),
        values.l4_only === true,
    ]);

const validLimit = (value: unknown, max: number) =>
    typeof value === "number" &&
    Number.isInteger(value) &&
    value >= 1 &&
    value <= max;

export type BlockedSession = Omit<
    ManagedServeQuote,
    "action" | "quote_sha256"
> & {
    action: "blocked";
    reserved: false;
    artifact_sha256: string;
    launch_blocked: CapacityBlock;
    launch_blockers: CapacityBlock[];
    inference_hold_usd: string;
    total_hold_usd: string;
    request_fit?: RequestFit;
};

function sessionIssue(state: string) {
    switch (state) {
        case "busy":
            return "GPU busy. Wait for requests to finish.";
        case "paused":
            return "Endpoint paused.";
        case "request_limit":
            return "No requests left.";
        case "budget_unavailable":
            return "Check the inference budget.";
        case "expired":
            return "Session expired. Check shutdown.";
        case "credentials_unavailable":
            return "Check the endpoint credentials.";
        case "controller_unavailable":
            return "Check the compute connection.";
        default:
            return "Session unavailable.";
    }
}

function verifiedQuote(
    quote: ManagedServeOffer | BlockedSession | null,
    parent: string,
    seconds: number,
    requests: number,
    idle: number,
    readyAt: number,
    l4: boolean,
): quote is ManagedServeQuote | BlockedSession {
    return Boolean(
        quote &&
        (quote.action === "start" || quote.action === "blocked") &&
        quote.run_id === parent &&
        (quote.idle_seconds ?? 0) === idle &&
        (quote.l4_only ?? false) === l4 &&
        (quote.ready_at ?? 0) === readyAt &&
        (!readyAt ||
            (Number.isSafeInteger(quote.prewarm_at) &&
                Number(quote.prewarm_at) < readyAt &&
                readyAt > Date.now() / 1000)) &&
        quote.serving_seconds === seconds &&
        quote.serving_requests === requests &&
        (quote.action === "start"
            ? !("launch_blocked" in quote || "launch_blockers" in quote) &&
              /^[a-f0-9]{64}$/.test(quote.quote_sha256)
            : quote.reserved === false &&
              !("quote_sha256" in quote) &&
              !!quote.launch_blockers?.length &&
              quote.launch_blocked?.reason ===
                  quote.launch_blockers[0].reason) &&
        Number.isFinite(Number(quote.max_serving_usd)) &&
        Number(quote.max_serving_usd) > 0 &&
        Number.isFinite(Number(quote.inference_reserve_per_request_usd)) &&
        Number(quote.inference_reserve_per_request_usd) > 0,
    );
}

const message = (error: unknown) =>
    error instanceof Error ? error.message : String(error);

/**
 * Opens "Start inference" for a stopped run's saved weights. Each change of the time or
 * request limit asks for a new cost estimate after `servingQuoteDelay`; a reply for older
 * limits is ignored, and submitting stays disabled until the estimate for the current
 * limits arrives. Submitting sends only that estimate's limits, amount and digest. An
 * interrupted submission stays pending in `studio.managed`, blocking another until it is
 * checked in Training. On success, opens the new session. Throws when the run ID is
 * invalid or a submission is pending; returns false when Studio is not connected.
 */
export function openSavedServing(
    studio: Studio,
    parent: {
        id: string;
        artifact_sha256?: string;
        original_startup_ms?: number | null;
        capacity_retry?: {
            serving_requests: number;
            serving_seconds: number;
            idle_seconds: number;
        };
    },
    match?: Extract<SavedModelMatch, { action: "start" }>,
): boolean {
    const parentId = parent.id;
    if (!/^[a-f0-9]{32}$/.test(parentId))
        throw new Error("Reopen the saved model.");
    if (studio.managed.pending)
        throw new Error("Check the previous submission in Training first.");
    const epoch = studio.epoch;
    const timers = studio.env.timers;
    const path = `/v1/managed-runs/${parentId}/serve`;
    const retry = parent.capacity_retry;
    const max = Math.min(
        studio.managed.catalog?.time_limits?.serving_seconds || 86400,
        retry?.serving_seconds ?? 86400,
    );
    const defaults = studio.managed.catalog?.session_defaults;
    const cluster = studio.managed.catalog?.execution === "kubernetes";
    if (
        match &&
        (match.run_id !== parentId ||
            !/^[a-f0-9]{64}$/.test(match.artifact_sha256) ||
            !validLimit(match.serving_seconds, max) ||
            !validLimit(match.serving_requests, 9999))
    )
        throw new Error("Review the saved model again.");
    const normalLimit = Math.min(max, 900);
    const suggestion = studio.managed.catalog?.serving_preview_seconds;
    const shorter =
        !match &&
        typeof suggestion === "number" &&
        validLimit(suggestion, normalLimit - 1) &&
        suggestion >= 60 &&
        suggestion * 1000 > (parent.original_startup_ms ?? 0);
    const limit =
        match?.serving_seconds ?? (shorter ? suggestion : normalLimit);
    const ceiling = Math.min(
        studio.managed.catalog?.idle_limit_seconds ?? 300,
        retry?.idle_seconds ?? 86400,
    );
    const idle = Math.min(
        retry?.idle_seconds ?? defaults?.idle_seconds ?? 120,
        ceiling,
    );
    const id = crypto.randomUUID();
    const reviewed = writable<BlockedSession | ManagedServeQuote | null>(null);
    const expired = writable("");
    let quote: ManagedServeOffer | null = null;
    const pin = studio.managed.catalog?.compute?.profile_sha256;
    if (pin !== undefined && !/^[a-f0-9]{64}$/.test(pin))
        throw new Error("Refresh compute before reopening the model.");
    const sameProfile = () =>
        pin === studio.managed.catalog?.compute?.profile_sha256;
    const currentReview = () =>
        !!quote &&
        sameProfile() &&
        sameServingOwner(studio.managed.catalog, quote) &&
        (quote.action !== "start" ||
            sessionPrices(studio.managed.catalog, quote) !== false);
    let artifact = match?.artifact_sha256 ?? parent.artifact_sha256;
    let revision = 0;
    let timer: unknown;

    const now = Math.floor(Date.now() / 1000);
    const fields: FieldSpec[] = [
        {
            name: "serving_seconds",
            type: "number",
            notifyOnInput: true,
            label: "Time limit, including startup (seconds)",
            ...(shorter
                ? {
                      hint: `Suggested ${limit} seconds based on the compute balance. Review the new estimate before starting.`,
                  }
                : {}),
            value: limit,
            min: 1,
            max,
            step: 1,
            required: true,
        },
        {
            name: "serving_requests",
            type: "number",
            notifyOnInput: true,
            label: "Requests after evaluation",
            value:
                match?.serving_requests ??
                Math.min(
                    retry?.serving_requests ?? defaults?.serving_requests ?? 5,
                    studio.managed.catalog?.inference_allowance
                        ?.remaining_requests || 5,
                ),
            min: 1,
            max: retry?.serving_requests ?? 9999,
            step: 1,
            required: true,
        },
        {
            name: "idle_seconds",
            type: "number",
            notifyOnInput: true,
            label: "Stop after inactivity (seconds)",
            value: Math.max(10, Math.min(idle, limit - 1)),
            min: 10,
            max: ceiling,
            step: 1,
            required: true,
            hint: `Each reply resets the timer. Choose 10 to ${ceiling} seconds, below the session length.`,
        },
        {
            name: "ready_at",
            label: "First request",
            value: "0",
            options: [
                { value: "0", label: "Start now" },
                ...[5, 10, 15, 30, 60].map((minutes) => {
                    const at = now + minutes * 60;
                    return {
                        value: String(at),
                        label: new Date(at * 1000).toLocaleTimeString(),
                    };
                }),
            ],
            hint: "Local time. Startup is estimated. Scheduling reserves one session now.",
        },
        { name: "l4_only", type: "checkbox", label: "Use NVIDIA L4 only" },
        { name: factsText, type: "note", label: "", hidden: true },
        { name: costText, type: "note", label: "", live: true },
        {
            name: "serving_scope",
            type: "note",
            label: cluster
                ? "Use the cluster’s inference pool. The saved model must pass evaluation before it can serve requests."
                : "The hold covers the time limit and cleanup. Storage and shared infrastructure are separate.",
        },
    ];
    const form = new FormState();
    form.seed(fields);
    const values = form.values;
    values[quotedLimits] = "";

    const current = () =>
        epoch === studio.epoch && studio.connected && studio.form === request;

    function refresh(delay: boolean): Promise<void> {
        timers.clearTimeout(timer);
        const ticket = ++revision;
        quote = null;
        reviewed.set(null);
        expired.set("");
        values[existingSession] = false;
        values[quotedLimits] = "";
        values[factsText] = "";
        const seconds = values.serving_seconds;
        const requests = values.serving_requests;
        const hardStop = hardStopOnly(seconds);
        const idle = hardStop ? 0 : values.idle_seconds;
        const readyAt = Number(values.ready_at ?? 0);
        const l4 = values.l4_only === true;
        const key = limits(values);
        if (cluster && (l4 || readyAt)) {
            values[costText] = "Start now on the connected cluster.";
            return Promise.resolve();
        }
        if (readyAt && hardStop) {
            values[costText] =
                "Start now or choose a longer session to schedule inference.";
            return Promise.resolve();
        }
        if (readyAt && (!idle || readyAt <= Date.now() / 1000)) {
            values[costText] = !idle
                ? "Set an idle limit for a scheduled start."
                : "Choose a future time.";
            return Promise.resolve();
        }
        if (!validLimit(seconds, max) || !validLimit(requests, 9999)) {
            values[costText] = "Enter the limits to see the cost.";
            return Promise.resolve();
        }
        if (
            typeof idle !== "number" ||
            !Number.isInteger(idle) ||
            (!hardStop && idle < 10) ||
            idle > ceiling ||
            idle >= Number(seconds)
        ) {
            values[costText] =
                `Use at least 10 idle seconds, up to ${ceiling} and below the time limit.`;
            return Promise.resolve();
        }
        values[costText] = "Checking limits and budget…";
        const update = async () => {
            if (!current() || ticket !== revision) return;
            try {
                if (!sameProfile()) {
                    values[costText] =
                        "Compute account changed. Review this model again.";
                    return;
                }
                const reply = await studio.api<
                    ManagedServeOffer | BlockedSession | null
                >(
                    `${path}?serving_seconds=${seconds}&serving_requests=${requests}&idle_seconds=${idle}&prefer_warm=true&include_blocked=true${readyAt ? `&ready_at=${readyAt}` : ""}${l4 ? "&l4_only=true" : ""}`,
                    pin ? { headers: { "X-Faraday-Profile-SHA256": pin } } : {},
                );
                if (!current() || ticket !== revision) return;
                if (pin && reply && !reply.profile_sha256) {
                    values[costText] =
                        "Update the Studio operator to verify the compute profile.";
                    return;
                }
                if (
                    !sameProfile() ||
                    (reply &&
                        (!sameServingOwner(studio.managed.catalog, reply) ||
                            (pin && reply.profile_sha256 !== pin)))
                ) {
                    values[costText] =
                        "Compute account changed. Review this model again.";
                    return;
                }
                if (artifact && reply?.artifact_sha256 !== artifact) {
                    values[costText] =
                        "Saved weights changed. Review the model again.";
                    return;
                }
                if (
                    reply?.run_id === parentId &&
                    (reply.action === "reuse" ||
                        reply.action === "wait" ||
                        (reply.action === "inspect" &&
                            reply.serving?.available === false &&
                            reply.serving.session_phase === "serving" &&
                            !!reply.serving.state &&
                            reply.serving.state !== "serving")) &&
                    !("quote_sha256" in reply) &&
                    typeof reply.serving?.session_id === "string" &&
                    /^[a-f0-9]{32}$/.test(reply.serving.session_id) &&
                    reply.additional_compute_hold_usd === "0"
                ) {
                    quote = reply;
                    values[existingSession] = true;
                    values[quotedLimits] = key;
                    values[costText] =
                        (reply.customer_compute
                            ? displayAccount(reply.customer_compute) + " · "
                            : "") +
                        (reply.action === "inspect"
                            ? sessionIssue(reply.serving.state ?? "") +
                              " Compute charges may continue."
                            : reply.action === "reuse"
                              ? "GPU already running."
                              : reply.serving.prewarm_at &&
                                  reply.serving.prewarm_at * 1000 > Date.now()
                                ? `GPU scheduled for ${new Date(reply.serving.prewarm_at * 1000).toLocaleString()}.`
                                : "GPU already starting.") +
                        " Existing limits apply. No new compute hold.";
                    return;
                }
                if (
                    !verifiedQuote(
                        reply,
                        parentId,
                        seconds as number,
                        requests as number,
                        idle,
                        readyAt,
                        l4,
                    )
                )
                    throw new Error(
                        "Unable to verify this estimate. Reopen the model.",
                    );
                artifact ??= reply.artifact_sha256;
                if (sessionPrices(studio.managed.catalog, reply) === false) {
                    values[costText] = "";
                    reviewed.set(reply);
                    return;
                }
                if (reply.action === "blocked") {
                    if (!/^[a-f0-9]{64}$/.test(reply.artifact_sha256))
                        throw new Error(
                            "Reopen the saved model to check its weights.",
                        );
                    const inference = managedMicros(reply.inference_hold_usd);
                    if (
                        inference !==
                            managedMicros(
                                reply.inference_reserve_per_request_usd,
                            ) *
                                BigInt(reply.serving_requests) ||
                        managedMicros(reply.total_hold_usd) !==
                            inference + managedMicros(reply.max_serving_usd)
                    )
                        throw new Error(
                            "Unable to verify the serving budget. Check again.",
                        );
                    const fit = checkedFit(
                        reply.request_fit,
                        {
                            serving_requests: reply.serving_requests,
                            limits_usd: {
                                requests: reply.inference_hold_usd,
                                combined: reply.total_hold_usd,
                            },
                        },
                        requests,
                        reply.launch_blockers,
                        false,
                    );
                    artifact = reply.artifact_sha256;
                    values[costText] = "";
                    reviewed.set({ ...reply, request_fit: fit });
                    return;
                }
                reviewed.set(reply);
                values[factsText] = servingQuoteFacts(reply);
                values[costText] = servingQuoteCost(
                    reply,
                    seconds as number,
                    requests as number,
                );
                quote = reply;
                values[quotedLimits] = key;
            } catch (error) {
                if (current() && ticket === revision)
                    values[costText] = message(error);
            }
        };
        if (!delay) return update();
        timer = timers.setTimeout(() => update(), servingQuoteDelay);
        return Promise.resolve();
    }

    const request: FormRequest = {
        title: retry ? "Retry with saved weights" : "Start inference",
        description: retry
            ? "AWS ran out of capacity. Review a new GPU session. The same tests must pass before you can send requests."
            : "Reuse one GPU across batches. It stops at the first limit.",
        fields,
        state: form,
        after: componentSection(() => import("./serving-budget.svelte"), {
            context: studioContext(studio),
            props: () => ({
                reviewed,
                expired,
                recheck(
                    review: BlockedSession | ManagedServeQuote,
                    reduce: boolean,
                ) {
                    if (
                        !current() ||
                        get(reviewed) !== review ||
                        limits(values) !== limits(review)
                    )
                        return;
                    if (reduce) {
                        if (review.action !== "blocked" || !review.request_fit)
                            return;
                        values.serving_requests =
                            review.request_fit.serving_requests;
                    }
                    void refresh(false);
                },
            }),
        }),
        update: (live: FormValues) => ({
            [factsText]: {
                label: String(live[factsText] ?? ""),
                hidden: !live[factsText],
            },
            [costText]: {
                label: String(live[costText] ?? ""),
                hidden:
                    !live[costText] ||
                    (!!live[quotedLimits] && !currentReview()),
            },
            ready_at: { hidden: cluster || !!retry || !!live[existingSession] },
            l4_only: { hidden: cluster || !!retry || !!live[existingSession] },
            serving_seconds: { hidden: !!live[existingSession] },
            serving_requests: { hidden: !!live[existingSession] },
            idle_seconds: {
                hidden:
                    !!live[existingSession] ||
                    hardStopOnly(live.serving_seconds),
            },
            serving_scope: { hidden: !!live[existingSession] },
        }),
        onChange: (name) => {
            if (
                [
                    "ready_at",
                    "l4_only",
                    "serving_seconds",
                    "serving_requests",
                    "idle_seconds",
                ].includes(name)
            )
                return refresh(true);
        },
        canSubmit: (live) =>
            live[quotedLimits] !== "" &&
            live[quotedLimits] === limits(live) &&
            currentReview(),
        submitLabel: (live) =>
            live[existingSession]
                ? "View session"
                : Number(live.ready_at)
                  ? "Schedule GPU"
                  : "Start serving",
        onSubmit: async (submitted) => {
            // An existing session keeps its limits. Only a new start submits editable fields.
            const requested = quote?.action === "start" ? submitted : values;
            if (
                !current() ||
                !quote ||
                !currentReview() ||
                values[quotedLimits] !== limits(requested)
            )
                throw new Error("Wait for a current cost estimate.");
            if (quote.action !== "start") {
                studio.closeForm(request);
                openManagedRun(studio, { id: quote.serving.session_id });
                return;
            }
            const {
                serving_seconds,
                serving_requests,
                max_serving_usd,
                quote_sha256,
            } = quote;
            const revisionAtSubmit = revision;
            let run;
            try {
                run = await submitManagedRun(
                    studio,
                    {
                        id,
                        serving_seconds,
                        serving_requests,
                        idle_seconds: quote.idle_seconds ?? 0,
                        ...(quote.ready_at ? { ready_at: quote.ready_at } : {}),
                        ...(quote.l4_only ? { l4_only: true } : {}),
                        max_serving_usd,
                        quote_sha256,
                    },
                    path,
                );
            } catch (error) {
                // Only a definitive rejection invalidates this quote. Keep an
                // uncertain submission for reconciliation with its original ID.
                if (
                    current() &&
                    revisionAtSubmit === revision &&
                    error instanceof ApiError &&
                    error.status === 409
                ) {
                    quote = null;
                    values[quotedLimits] = "";
                    values[costText] = "";
                    values[factsText] = "";
                    expired.set(
                        error.message ||
                            "Review the new estimate before starting.",
                    );
                    return FormState.keepOpen;
                }
                throw error;
            }
            if (epoch !== studio.epoch || !studio.connected) return;
            studio.modelInventory.loaded = false;
            if (!run) {
                studio.notify(
                    "Check the submission in Training before trying again.",
                    true,
                );
                return;
            }
            openManagedRun(studio, run);
        },
        onClose: () => {
            timers.clearTimeout(timer);
            revision++;
        },
    };
    if (!studio.openForm(request)) return false;
    void refresh(false);
    return true;
}
