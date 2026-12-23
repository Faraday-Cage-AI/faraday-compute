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

export interface MissFilter {
    model: string;
    criterion: Criterion | null;
    index: number;
}

export interface ReplyContext {
    prompt: string;
    observations?: { tool: string; result: string }[];
}

export interface MissDetail extends MissFilter, ReplyContext {
    total: number;
    task_id: string;
    repetition: number;
    reply: string;
    accepted: boolean;
    criteria: Partial<Record<Criterion, boolean>>;
    revision: string | null;
}

export interface ReviewResult {
    run_id: string;
    total: number;
    reviewed: number;
    excluded: number;
    model_requests_made: number;
    review_digest?: string;
    miss?: MissDetail;
    pair?: ReplyContext & {
        id: string;
        a: string;
        b: string;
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
        exact_match_conflicts?: number;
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

export const reviewUsd = (n: number | null) =>
    n === null
        ? "—"
        : n === 0
          ? "$0"
          : n < 0.00000001
            ? "<$0.00000001"
            : "$" + n.toLocaleString("en-US", { maximumFractionDigits: 8 });
export const reviewTime = (n: number | null) =>
    n === null
        ? "—"
        : n.toLocaleString(undefined, { maximumFractionDigits: 1 }) + " ms";
