import type { Studio } from "#lib/state/studio.svelte.ts";

export const generationPath = "/v1/data/synthetic-examples";
export type Rule = {
    task: "compare" | "difference" | "extract" | "order_release";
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
export const practiceTasks = {
    repair: "Repairs remaining",
    shipment: "Unshipped units",
    inspection: "Inspection limits",
    parts: "Stock shortages",
} as const;
export type PracticeTask = keyof typeof practiceTasks;
export type PracticeRecipe = {
    task: PracticeTask;
    count: number;
    seed: number;
};
export type PracticeSet = { recipe: PracticeRecipe; data: Generated };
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
    recipe: Recipe | PracticeRecipe,
    offset = 0,
) {
    const { count, task } = recipe;
    const practice = !("pairs" in recipe);
    const edge_percent = practice ? 50 : recipe.edge_percent;
    const pairs = practice ? false : recipe.pairs;
    const data = await studio.post<
        Generated & {
            version?: string;
            recipe?: PracticeRecipe & { offset: number };
        }
    >(practice ? "/v1/data/record-practice" : generationPath, {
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
        data.metric !==
            (practice || task === "extract" ? "json_match" : "exact_match") ||
        (task === "order_release" && data.version !== "order-release-v1") ||
        (practice &&
            (data.version !== "record-practice-v1" ||
                data.recipe?.task !== task ||
                data.recipe.seed !== recipe.seed ||
                data.recipe.offset !== offset ||
                data.recipe.count !== count)) ||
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
