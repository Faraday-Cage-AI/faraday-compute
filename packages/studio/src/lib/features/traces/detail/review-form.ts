import type { FieldSpec, FieldValues } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { Reopen } from "./trace.ts";
import type { TraceDetail } from "./types.ts";

export type TraceDecision = "approve" | "reject";

/** The fields of the review form for `decision`. */
export function traceReviewFields(decision: TraceDecision): FieldSpec[] {
    const approve = decision === "approve";
    return [
        ...(approve
            ? ([
                  {
                      name: "expected",
                      label: "Correct answer",
                      type: "textarea",
                      required: true,
                      maxLength: 16000,
                      hint: "Write the answer you want the model to learn. The recorded answer is not pre-approved.",
                  },
                  {
                      name: "group",
                      label: "Business-entity group",
                      required: true,
                      maxLength: 200,
                      placeholder: "order-SO-1042",
                      hint: "Use the same group for related records so they stay in one train/test split.",
                  },
                  {
                      name: "metric",
                      label: "Compare answers by",
                      options: [
                          { value: "exact_match", label: "Exact text" },
                          { value: "json_match", label: "JSON structure" },
                      ],
                      required: true,
                  },
              ] satisfies FieldSpec[])
            : []),
        {
            name: "review_ref",
            label: "Review reference",
            required: true,
            maxLength: 1000,
            placeholder: "Review note or source evidence",
        },
        {
            name: "confirm",
            label: approve
                ? "I checked the answer, tool results and any later outcomes"
                : "This example should not be used",
            type: "checkbox",
            required: true,
        },
    ];
}

/**
 * The `POST /v1/traces/{id}/review` body. It names the content and outcome digests the
 * reviewer saw, so a review of older evidence is refused.
 */
export function traceReviewBody(
    values: FieldValues,
    record: TraceDetail,
    decision: TraceDecision,
) {
    const { confirm, ...rest } = values;
    void confirm;
    return {
        ...rest,
        digest: record.digest,
        outcomes_digest: record.outcomes?.digest ?? null,
        decision,
    };
}

/** Opens "Write the reviewed answer" or "Reject this example" for the displayed trace. */
export function reviewTrace(
    studio: Studio,
    record: TraceDetail,
    decision: TraceDecision,
    reopen: Reopen,
): boolean {
    const approve = decision === "approve";
    return studio.openForm({
        title: approve ? "Write the reviewed answer" : "Reject this example",
        description: approve
            ? "Use the source evidence to write the correct answer. The original stays unchanged."
            : "The trace stays in the inbox until its expiry. It cannot enter an export.",
        fields: traceReviewFields(decision),
        submitLabel: approve ? "Approve example" : "Reject example",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            await studio.post(
                `/v1/traces/${encodeURIComponent(record.id)}/review`,
                traceReviewBody(values, record, decision),
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            await reopen();
            studio.notify(
                approve ? "Reviewed answer saved." : "Example rejected.",
            );
        },
    });
}
