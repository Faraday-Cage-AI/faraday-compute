import type { Studio } from "#lib/state/studio.svelte.ts";
import { reportPath } from "./report-poll.svelte.ts";

export const priceLabels = {
    plan: "Full cost plan",
    recorded: "Recorded charges",
    tokens: "Token estimates",
};
export type PriceKey = keyof typeof priceLabels;
export interface TaskEconomics {
    run_id: string;
    baseline: string;
    deadline_ms: number;
    matches_plan: boolean;
    planned_deadline_ms: number | null;
    monthly_attempts: number | null;
    state: "analysed" | "unavailable";
    reason?: string;
    groups: number;
    trials_per_model: number;
    tasks_per_model: number;
    cost_assumptions: { state: string };
    rows: {
        model: string;
        correct: number;
        correct_late: number;
        correct_on_time: number;
        missed: number;
        lost: number;
        gained: number;
        regressions: { task_id: string; repetition: number; reason: string }[];
        p95_ms: number;
        cheaper_from_monthly_attempts: number | null;
        prices: Record<
            PriceKey,
            {
                usd_per_success: string | null;
                total_usd: string | null;
                warmup_usd: string | null;
                savings_pct: number | null;
            }
        >;
    }[];
}

export const priceKeys = Object.keys(priceLabels) as PriceKey[];

export function defaultPrice(data: TaskEconomics): PriceKey {
    return (
        priceKeys.find((k) =>
            data.rows.every((r) => r.prices[k].total_usd != null),
        ) ?? "recorded"
    );
}

export function priceChange(pct: number | null) {
    if (pct == null || !Number.isFinite(pct)) return "";
    if (pct === 0) return "Same unit cost";
    const amount = Math.abs(pct);
    const value =
        amount < 0.1
            ? "<0.1"
            : amount > 99.9 && amount < 100
              ? ">99.9"
              : amount.toLocaleString(undefined, { maximumFractionDigits: 1 });
    return value + (pct > 0 ? "% lower" : "% higher");
}

export async function readTaskEconomics(
    studio: Studio,
    id: string,
    models: string[],
    baseline: string,
    deadline: number,
) {
    const query = new URLSearchParams({
        deadline_ms: String(deadline),
        baseline,
    });
    const result = await studio.api<TaskEconomics>(
        reportPath(id) + "/task-economics?" + query,
    );
    if (
        result.run_id !== id ||
        result.baseline !== baseline ||
        (result.state !== "unavailable" &&
            (result.state !== "analysed" ||
                result.deadline_ms !== deadline ||
                result.rows[0]?.model !== baseline ||
                result.rows.length !== models.length ||
                !models.every((m) => result.rows.some((r) => r.model === m))))
    )
        throw new Error(
            "This cost comparison does not match the selected run.",
        );
    return result;
}
