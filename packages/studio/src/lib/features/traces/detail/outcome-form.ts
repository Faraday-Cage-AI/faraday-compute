import {
    slugField,
    type FieldSpec,
    type FieldValues,
} from "#lib/forms/index.ts";
import { timestamp } from "#lib/format/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { traceAvailable, type Reopen } from "./trace.ts";
import type { TraceDetail, TraceOutcome } from "./types.ts";

export const outcomeBasis: Record<string, string> = {
    system_record: "Reported from a system",
    human_feedback: "Human feedback",
    model_judgment: "Model judgment",
};

/** A trace keeps at most this many outcomes, corrections included. */
export const outcomeLimit = 16;

/** What the outcomes section shows for a trace. */
export function traceOutcomeSummary(record: TraceDetail) {
    const items = record.outcomes?.items ?? [];
    const available = traceAvailable(record.status);
    const permitted = Boolean(record.body.consent?.fields.includes("outcomes"));
    const replaced = new Set(
        items.map((item) => item.supersedes).filter(Boolean),
    );
    return {
        items,
        available,
        permitted,
        replaced,
        canAdd: available && permitted && items.length < outcomeLimit,
        full: available && items.length >= outcomeLimit,
        /** New evidence arrived after the answer was approved. */
        changed:
            record.status === "approved" &&
            items.length > 0 &&
            record.review?.outcomes_digest !== record.outcomes?.digest,
    };
}

/** The form fields, starting from `previous` when correcting an outcome. */
export function traceOutcomeFields(
    record: TraceDetail,
    previous?: TraceOutcome,
    now = new Date(),
): FieldSpec[] {
    return [
        {
            ...slugField(
                "signal",
                "Result being checked",
                previous?.body.signal || "",
            ),
            readonly: Boolean(previous),
            hint: "A consistent name, such as shipment-approved. Success or failure refers to this result.",
        },
        {
            name: "value",
            label: "Result",
            required: true,
            value: "",
            options: [
                { value: "", label: "Choose a result" },
                "success",
                "failure",
                "inconclusive",
            ],
        },
        {
            name: "basis",
            label: "Based on",
            required: true,
            value: "",
            options: [
                { value: "", label: "Choose the evidence source" },
                ...Object.entries(outcomeBasis).map(([value, label]) => ({
                    value,
                    label,
                })),
            ],
        },
        {
            name: "observed_at",
            label: "Observed at (UTC)",
            value: now.toISOString(),
            required: true,
            hint: "When this result occurred, in ISO format with a timezone. Keep this time unchanged when retrying.",
        },
        {
            name: "evidence_ref",
            label: "Evidence reference",
            required: true,
            maxLength: 1000,
            placeholder: "Event, feedback or review reference",
            hint: "Use a reference without secrets. This does not fetch or verify the source.",
        },
        {
            name: "note",
            label: "What happened",
            type: "textarea",
            maxLength: 4000,
            placeholder: "Describe the result using only approved fields.",
        },
        {
            name: "outcome_note",
            type: "note",
            label: `${previous ? `Replaces ${previous.body.signal} (${previous.body.value}). ` : ""}Expires with the original trace on ${timestamp(record.expires_at)}. Submission does not verify the business result.`,
        },
    ];
}

/**
 * The `POST /v1/trace-outcomes` body. `outcomeId` stays the same for every submission of
 * one form opening, so a retried request cannot record the outcome twice.
 */
export function traceOutcomeBody(
    values: FieldValues,
    record: TraceDetail,
    outcomeId: string,
    previous?: TraceOutcome,
) {
    if (previous && values.signal !== previous.body.signal)
        throw new Error("A correction must keep the same result name.");
    const observed = String(values.observed_at ?? "");
    const time = new Date(observed);
    if (
        !/([zZ]|[+-]\d{2}:\d{2})$/.test(observed) ||
        Number.isNaN(time.getTime())
    )
        throw new Error(
            "Use an ISO timestamp with a timezone, such as 2026-12-09T10:00:00Z.",
        );
    return {
        ...values,
        outcome_id: outcomeId,
        project: record.project,
        trace_id: record.trace_id,
        observed_at: time.toISOString(),
        ...(previous ? { supersedes: previous.id } : {}),
    };
}

/** Opens "Add a later outcome", or "Correct an outcome" for the outcome `replaces`. */
export function recordTraceOutcome(
    studio: Studio,
    record: TraceDetail,
    replaces: string | undefined,
    reopen: Reopen,
): boolean {
    const previous = replaces
        ? record.outcomes?.items.find((item) => item.id === replaces)
        : undefined;
    const outcomeId = crypto.randomUUID();
    return studio.openForm({
        title: previous ? "Correct an outcome" : "Add a later outcome",
        description:
            "Record what happened after this response. The original answer and any training approval stay unchanged.",
        fields: traceOutcomeFields(record, previous),
        submitLabel: previous ? "Save correction" : "Save outcome",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            await studio.post(
                "/v1/trace-outcomes",
                traceOutcomeBody(values, record, outcomeId, previous),
            );
            if (studio.epoch !== epoch) return;
            await reopen();
            studio.notify(
                previous
                    ? "Correction saved. The earlier result remains in history."
                    : "Outcome saved. Training approval is unchanged.",
            );
        },
    });
}
