import type { ApiError } from "#lib/api/errors.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { openEnvironmentReport } from "../open.ts";
import type { EnvironmentPreview } from "../types.ts";
import { verifyReviewPlan } from "./reply-review.ts";
import { compareEnvironment, showEnvironmentPreview } from "./actions.ts";
import type { ComparisonIssue, ComparisonPlan } from "./types.ts";

/** What the preview says about its submission. */
export type SubmissionStatus =
    | { kind: "idle" }
    | { kind: "submitting" }
    /** The server refused this attempt before saving a run. A fresh preview is needed. */
    | { kind: "rejected"; issues: ComparisonIssue[] }
    /** The run was saved; `message` is why opening its report failed. */
    | { kind: "saved"; message: string }
    /** Whether the run was saved is unknown. */
    | { kind: "unknown"; message: string };

export const previewKey = (preview: EnvironmentPreview) =>
    `environment-preview:${preview.runId}`;

/** Whether `preview` is still the comparison under review and its view is open. */
export function previewOpen(
    studio: Studio,
    preview: EnvironmentPreview,
): boolean {
    return (
        studio.connected &&
        studio.environmentPreview === preview &&
        studio.detail?.key === previewKey(preview)
    );
}

interface Admission {
    run_id?: string;
    state?: string;
    issues?: ComparisonIssue[];
}

/**
 * Submits the approved preview once, with `headers` from `comparisonHeaders`. The preview
 * is marked started first, so it can never be sent again. A rejected admission marks it
 * as needing a fresh review; a saved or unknown outcome points to the saved report.
 * Rejects with the request's error after reporting it.
 */
export async function submitComparison(
    studio: Studio,
    preview: EnvironmentPreview,
    headers: Record<string, string>,
    show: (status: SubmissionStatus) => void,
): Promise<void> {
    if (preview.started || preview.needsReview)
        throw new Error(
            "Refresh the preview or inspect the saved report before starting another run.",
        );
    const key = previewKey(preview);
    const epoch = studio.epoch;
    preview.started = true;
    studio.retitleDetail(key, "Review comparison", "Submitting comparison");
    show({ kind: "submitting" });
    let accepted = false;
    try {
        await studio.api(
            `/v1/environments/${encodeURIComponent(preview.id)}/runs`,
            {
                method: "POST",
                headers,
                body: JSON.stringify({
                    ...preview.plan.spec,
                    approved: true,
                    approved_plan: preview.plan.approval_digest,
                }),
            },
        );
        accepted = true;
        await studio.refresh();
        if (epoch === studio.epoch && previewOpen(studio, preview))
            openEnvironmentReport(studio, preview.runId);
    } catch (error) {
        if (epoch === studio.epoch && previewOpen(studio, preview)) {
            const failure = error as ApiError;
            const admission = (failure.comparisonAdmission ??
                null) as Admission | null;
            const ours =
                failure.status === 409 && admission?.run_id === preview.runId;
            if (!accepted && ours && admission?.state === "rejected") {
                preview.started = false;
                preview.needsReview = true;
                show({ kind: "rejected", issues: admission.issues ?? [] });
                studio.retitleDetail(key, "Review comparison", "Not submitted");
            } else {
                const known =
                    accepted || (ours && admission?.state === "existing");
                studio.retitleDetail(
                    key,
                    "Review comparison",
                    known ? "Comparison saved" : "Status unconfirmed",
                );
                show({
                    kind: known ? "saved" : "unknown",
                    message: failure.message ?? String(error),
                });
            }
        }
        throw error;
    }
}

/** Reads a fresh preview of the same choices, unless the run started meanwhile. */
export async function recheckPreview(
    studio: Studio,
    preview: EnvironmentPreview,
): Promise<void> {
    if (preview.started) return;
    const epoch = studio.epoch;
    const plan = await studio.post<ComparisonPlan>(
        `/v1/environments/${encodeURIComponent(preview.id)}/benchmark-plan`,
        preview.plan.spec,
    );
    if (epoch === studio.epoch && previewOpen(studio, preview)) {
        const previous = preview.plan as ComparisonPlan;
        if (previous.spec?.blind_review)
            verifyReviewPlan(
                plan,
                preview.id,
                previous.spec,
                previous.dataset_id,
            );
        showEnvironmentPreview(studio, preview.id, plan);
    }
}

/** Reopens the comparison form with the preview's choices. A new review is needed. */
export function editPreview(studio: Studio, preview: EnvironmentPreview): void {
    if (!preview.started)
        compareEnvironment(studio, preview.id, preview.plan.spec ?? {});
}
