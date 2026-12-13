import {
    FormState,
    type FieldSpec,
    type FormValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import { managedMoney, sessionDuration, submitManagedRun } from "./managed.ts";
import { openManagedRun } from "./open.ts";
import type {
    ManagedRun,
    ManagedServeQuote,
    ManagedServeOffer,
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
        (short ? "This limit may expire before the model is ready. " : "") +
        `${managedMoney(quote.max_serving_usd)} compute hold · ` +
        `${managedMoney(requests * Number(quote.inference_reserve_per_request_usd))} request hold · No training charge`
    );
}

const limits = (seconds: unknown, requests: unknown, idle: unknown) =>
    `${Number(seconds)}:${Number(requests)}:${idle}`;

const validLimit = (value: unknown, max: number) =>
    typeof value === "number" &&
    Number.isInteger(value) &&
    value >= 1 &&
    value <= max;

function verifiedQuote(
    quote: ManagedServeOffer | null,
    parent: string,
    seconds: number,
    requests: number,
    idle: number,
): quote is ManagedServeQuote {
    return Boolean(
        quote &&
        quote.action === "start" &&
        quote.run_id === parent &&
        (quote.idle_seconds ?? 0) === idle &&
        quote.serving_seconds === seconds &&
        quote.serving_requests === requests &&
        /^[a-f0-9]{64}$/.test(quote.quote_sha256) &&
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
    parent: { id: string } & Partial<ManagedRun>,
): boolean {
    const parentId = parent.id;
    if (!/^[a-f0-9]{32}$/.test(parentId))
        throw new Error("Reopen the saved model.");
    if (studio.managed.pending)
        throw new Error("Check the previous submission in Training first.");
    const epoch = studio.epoch;
    const timers = studio.env.timers;
    const path = `/v1/managed-runs/${parentId}/serve`;
    const max = studio.managed.catalog?.time_limits?.serving_seconds || 86400;
    const defaults = studio.managed.catalog?.session_defaults;
    const limit = Math.min(max, 900);
    const idle = defaults?.idle_seconds ?? 120;
    const id = crypto.randomUUID();
    let quote: ManagedServeOffer | null = null;
    let revision = 0;
    let timer: unknown;

    const fields: FieldSpec[] = [
        {
            name: "serving_seconds",
            type: "number",
            notifyOnInput: true,
            label: "Time limit, including startup (seconds)",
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
            value: Math.min(
                defaults?.serving_requests ?? 5,
                studio.managed.catalog?.inference_allowance
                    ?.remaining_requests || 5,
            ),
            min: 1,
            max: 9999,
            step: 1,
            required: true,
        },
        {
            name: "idle_seconds",
            type: "number",
            notifyOnInput: true,
            label: "Stop after inactivity (seconds)",
            value: limit > idle ? idle : 0,
            min: 0,
            max,
            step: 1,
            required: true,
            hint: "Starts when ready. Each reply resets the timer. Set 0 to disable.",
        },
        { name: factsText, type: "note", label: "", hidden: true },
        { name: costText, type: "note", label: "", live: true },
        {
            name: "serving_scope",
            type: "note",
            label: "The hold covers the time limit and cleanup. Storage and shared infrastructure are separate.",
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
        values[existingSession] = false;
        values[quotedLimits] = "";
        values[factsText] = "";
        const seconds = values.serving_seconds;
        const requests = values.serving_requests;
        const idle = values.idle_seconds;
        if (!validLimit(seconds, max) || !validLimit(requests, 9999)) {
            values[costText] = "Enter the limits to see the cost.";
            return Promise.resolve();
        }
        if (
            typeof idle !== "number" ||
            !Number.isInteger(idle) ||
            (idle !== 0 && (idle < 10 || idle >= Number(seconds)))
        ) {
            values[costText] =
                "Use 0 or at least 10 idle seconds, below the time limit.";
            return Promise.resolve();
        }
        values[costText] = "Checking limits and budget…";
        const update = async () => {
            if (!current() || ticket !== revision) return;
            try {
                const reply = await studio.api<ManagedServeOffer | null>(
                    `${path}?serving_seconds=${seconds}&serving_requests=${requests}&idle_seconds=${idle}&prefer_warm=true`,
                );
                if (!current() || ticket !== revision) return;
                if (
                    reply?.run_id === parentId &&
                    (reply.action === "reuse" || reply.action === "wait") &&
                    typeof reply.serving?.session_id === "string" &&
                    /^[a-f0-9]{32}$/.test(reply.serving.session_id) &&
                    reply.additional_compute_hold_usd === "0"
                ) {
                    quote = reply;
                    values[existingSession] = true;
                    values[quotedLimits] = limits(seconds, requests, idle);
                    values[costText] =
                        (reply.action === "reuse"
                            ? "GPU already running."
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
                    )
                )
                    throw new Error(
                        "Unable to verify this estimate. Reopen the model.",
                    );
                values[factsText] = servingQuoteFacts(reply);
                values[costText] = servingQuoteCost(
                    reply,
                    seconds as number,
                    requests as number,
                );
                quote = reply;
                values[quotedLimits] = limits(seconds, requests, idle);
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
        title: "Start inference",
        description:
            "Reuse one GPU across batches. It stops at the first limit.",
        fields,
        state: form,
        update: (live: FormValues) => ({
            [factsText]: {
                label: String(live[factsText] ?? ""),
                hidden: !live[factsText],
            },
            [costText]: { label: String(live[costText] ?? "") },
            serving_seconds: { hidden: !!live[existingSession] },
            serving_requests: { hidden: !!live[existingSession] },
            idle_seconds: { hidden: !!live[existingSession] },
            serving_scope: { hidden: !!live[existingSession] },
        }),
        onChange: (name) => {
            if (
                [
                    "serving_seconds",
                    "serving_requests",
                    "idle_seconds",
                ].includes(name)
            )
                return refresh(true);
        },
        canSubmit: (live) =>
            live[quotedLimits] !== "" &&
            live[quotedLimits] ===
                limits(
                    live.serving_seconds,
                    live.serving_requests,
                    live.idle_seconds,
                ),
        submitLabel: (live) =>
            live[existingSession] ? "View session" : "Start serving",
        onSubmit: async (submitted) => {
            // An existing session keeps its limits. Only a new start submits editable fields.
            const requested = quote?.action === "start" ? submitted : values;
            if (
                !current() ||
                !quote ||
                values[quotedLimits] !==
                    limits(
                        requested.serving_seconds,
                        requested.serving_requests,
                        requested.idle_seconds,
                    )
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
            const run = await submitManagedRun(
                studio,
                {
                    id,
                    serving_seconds,
                    serving_requests,
                    idle_seconds: quote.idle_seconds ?? 0,
                    max_serving_usd,
                    quote_sha256,
                },
                path,
            );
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
