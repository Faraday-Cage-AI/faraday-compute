import { type Studio } from "#lib/state/studio.svelte.ts";
import { environmentRunState } from "./messages.ts";
import type { ComparisonReport } from "./types.ts";

export type Choice = "a" | "b" | "tie" | "neither";

export const criteria = [
    { id: "grounding", label: "Sticks to the facts" },
    { id: "relevance", label: "Answers the request" },
    { id: "next_step", label: "Gives a clear next step" },
    { id: "instructions", label: "Follows instructions" },
    { id: "tone", label: "Uses the right tone" },
] as const;
export type Criterion = (typeof criteria)[number]["id"];

export interface ReviewResult {
    run_id: string;
    total: number;
    reviewed: number;
    excluded: number;
    model_requests_made: number;
    pair?: {
        id: string;
        prompt: string;
        a: string;
        b: string;
        observations?: { tool: string; result: string }[];
    };
    summary?: {
        models: {
            model: string;
            wins: number;
            accepted: number;
            criteria?: Partial<
                Record<Criterion, { met: number; rated: number }>
            >;
            recorded_usd: number | null;
            usd_per_accepted: number | null;
            p50_ms: number | null;
            p95_ms: number | null;
        }[];
        ties: number;
        neither: number;
        agreement: { matches: number; comparisons: number };
        revisions: {
            task_id: string;
            request: string;
            repetition: number;
            revision: string;
        }[];
    };
}

/** Plan eligibility only. The operator verifies live retention on every read and vote. */
export function reviewModels(report: ComparisonReport): string[] {
    const spec = report.plan?.spec;
    if (
        !report.id ||
        report.status !== "completed" ||
        environmentRunState(report) !== "completed" ||
        spec?.split !== "dev" ||
        spec.prompt_search ||
        spec.evaluation_policy_id ||
        (spec.protocol !== "direct_answer" && spec.protocol !== "json_actions")
    )
        return [];
    return (spec.models ?? []).filter((name) => {
        const capture = report.plan?.capture_contracts?.[name];
        return (
            capture?.mode === "content" && capture.fields?.includes("output")
        );
    });
}

export function openReplyReview(studio: Studio, report: ComparisonReport) {
    const models = reviewModels(report);
    if (
        !report.id ||
        models.length < 2 ||
        studio.workspace?.workspace_role === "viewer"
    )
        return;
    studio.openDetail({
        key: "reply-review:" + report.id,
        title: "Compare replies",
        label: "Blind review",
        view: "reply-review",
        params: { id: report.id, models: models.join(",") },
    });
}
