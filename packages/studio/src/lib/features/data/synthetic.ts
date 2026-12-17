import type { Studio } from "#lib/state/studio.svelte.ts";

export const generationPath = "/v1/data/synthetic-examples";
export type Rule = {
    task: "compare" | "difference" | "extract";
    left: string;
    right: string;
    yes: string;
    no: string;
};
export type Recipe = Rule & {
    count: number;
    edge_percent: number;
    seed: number;
    pairs: boolean;
};
export const stockRecipe: Recipe = {
    task: "compare",
    left: "Available",
    right: "Requested",
    yes: "ship",
    no: "hold",
    count: 60,
    seed: 42,
    edge_percent: 25,
    pairs: false,
};
export type Generated = {
    count: number;
    edge_cases: number;
    model_requests: number;
    evidence_kind: string;
    labels: Record<string, number> | null;
    rows: {
        row: number;
        prompt: string;
        answer: string;
        rejected?: string;
        group: string;
    }[];
    metric: string;
};

export async function requestExamples(
    studio: Studio,
    recipe: Recipe,
    offset = 0,
) {
    const { count, edge_percent, task, pairs } = recipe;
    const data = await studio.post<Generated>(generationPath, {
        ...recipe,
        offset,
    });
    const edges = (n: number) => Math.round((n * edge_percent) / 100);
    if (
        data?.evidence_kind !== "synthetic" ||
        data.model_requests !== 0 ||
        data.count !== count ||
        data.rows?.length !== count ||
        data.edge_cases !== edges(offset + count) - edges(offset) ||
        data.metric !== (task === "extract" ? "json_match" : "exact_match") ||
        new Set(data.rows.map((r) => r.group)).size !== count ||
        data.rows.some(
            (r, i) =>
                r.row !== offset + i + 1 ||
                !r.group ||
                !r.prompt ||
                !r.answer ||
                !!r.rejected !== pairs,
        )
    )
        throw new Error("The preview is incomplete. Try again.");
    return data;
}
