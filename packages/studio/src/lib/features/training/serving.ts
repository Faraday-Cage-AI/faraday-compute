import {
    FormState,
    type FieldSpec,
    type FormValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import { managedMoney, sessionDuration, submitManagedRun } from "./managed.ts";
import { openManagedRun } from "./open.ts";
import type { ManagedRun, ManagedServeQuote } from "./types.ts";

/** Milliseconds between a limit change and the cost estimate request. */
export const servingQuoteDelay = 250;

// Form values that are not fields: the cost text the note shows, and the limits of the
// quote that arrived, which `canSubmit` reads so the button follows the quote.
const costText = "serving_cost";
const factsText = "serving_facts";
const quotedLimits = "serving_quote";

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

const limits = (seconds: unknown, requests: unknown) =>
    `${Number(seconds)}:${Number(requests)}`;

const validLimit = (value: unknown, max: number) =>
    typeof value === "number" &&
    Number.isInteger(value) &&
    value >= 1 &&
    value <= max;

function verifiedQuote(
    quote: ManagedServeQuote | null,
    parent: string,
    seconds: number,
    requests: number,
): quote is ManagedServeQuote {
    return Boolean(
        quote &&
        quote.run_id === parent &&
        quote.serving_seconds === seconds &&
        quote.serving_requests === requests &&
        /^[a-f0-9]{64}$/.test(quote.quote_sha256) &&
        Number.isFinite(Number(quote.max_serving_usd)) &&
        Number.isFinite(Number(quote.inference_reserve_per_request_usd)),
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
    const id = crypto.randomUUID();
    let quote: ManagedServeQuote | null = null;
    let revision = 0;
    let timer: unknown;

    const fields: FieldSpec[] = [
        {
            name: "serving_seconds",
            type: "number",
            label: "Time limit, including startup (seconds)",
            value: Math.min(max, 900),
            min: 1,
            max,
            step: 1,
            required: true,
        },
        {
            name: "serving_requests",
            type: "number",
            label: "Requests after evaluation",
            value: 5,
            min: 1,
            max: 9999,
            step: 1,
            required: true,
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
        values[quotedLimits] = "";
        values[factsText] = "";
        const seconds = values.serving_seconds;
        const requests = values.serving_requests;
        if (!validLimit(seconds, max) || !validLimit(requests, 9999)) {
            values[costText] = "Enter both limits to see the cost.";
            return Promise.resolve();
        }
        values[costText] = "Checking limits and budget…";
        const update = async () => {
            if (!current() || ticket !== revision) return;
            try {
                const reply = await studio.api<ManagedServeQuote | null>(
                    `${path}?serving_seconds=${seconds}&serving_requests=${requests}`,
                );
                if (!current() || ticket !== revision) return;
                if (
                    !verifiedQuote(
                        reply,
                        parentId,
                        seconds as number,
                        requests as number,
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
                values[quotedLimits] = limits(seconds, requests);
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
        description: "Use the saved model. Serving stops at the first limit.",
        fields,
        state: form,
        update: (live: FormValues) => ({
            [factsText]: {
                label: String(live[factsText] ?? ""),
                hidden: !live[factsText],
            },
            [costText]: { label: String(live[costText] ?? "") },
        }),
        onChange: (name) => {
            if (name === "serving_seconds" || name === "serving_requests")
                return refresh(true);
        },
        canSubmit: (live) =>
            live[quotedLimits] !== "" &&
            live[quotedLimits] ===
                limits(live.serving_seconds, live.serving_requests),
        submitLabel: "Start serving",
        onSubmit: async (submitted) => {
            if (
                !current() ||
                !quote ||
                quote.serving_seconds !== Number(submitted.serving_seconds) ||
                quote.serving_requests !== Number(submitted.serving_requests)
            )
                throw new Error("Wait for a current cost estimate.");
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
