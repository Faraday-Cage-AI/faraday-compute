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
    input_format?: "json" | "worksheet";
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
    order_release: "Stock and QA decisions",
} as const;
export const orderPracticeCount = 480;
export type PracticeTask = keyof typeof practiceTasks;
export type PracticeRecipe = {
    task: PracticeTask;
    count: number;
    seed: number;
    varied_wording?: true;
};
export type PracticeSet = { recipe: PracticeRecipe | Recipe; data: Generated };
export function matchedOrders(recipe: Recipe | PracticeRecipe | undefined) {
    return recipe?.task === "order_release" && !("pairs" in recipe);
}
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

function validOrderGroups(rows: Generated["rows"]) {
    if (
        rows.length % 4 ||
        new Set(rows.map((r) => r.prompt)).size !== rows.length
    )
        return false;
    const groups = new Set<string>();
    for (let i = 0; i < rows.length; i += 4) {
        const group = rows[i].group;
        const block = rows.slice(i, i + 4);
        if (
            groups.has(group) ||
            block.some((r) => r.group !== group) ||
            block.filter((r) => r.answer === "ship").length !== 1 ||
            block.filter((r) => r.answer === "hold").length !== 3
        )
            return false;
        groups.add(group);
    }
    return true;
}

export async function requestExamples(
    studio: Studio,
    recipe: Recipe | PracticeRecipe,
    offset = 0,
) {
    const { count, task } = recipe;
    const practice = !("pairs" in recipe);
    const matched = matchedOrders(recipe);
    const notes = practice && recipe.varied_wording === true;
    const practiceVersion = notes
        ? "order-notes-v1"
        : matched
          ? "order-checks-v1"
          : "record-practice-v1";
    const edge_percent = practice ? 50 : recipe.edge_percent;
    const pairs = practice ? false : recipe.pairs;
    const data = await studio.post<
        Generated & {
            version?: string;
            recipe?: Record<string, unknown>;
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
        (!practice &&
            recipe.input_format &&
            (data.version !==
                (recipe.input_format === "json"
                    ? "numeric-json-v1"
                    : "numeric-v1") ||
                data.recipe?.offset !== offset ||
                !Object.entries(recipe).every(
                    ([k, v]) => data.recipe?.[k] === v,
                ))) ||
        data.edge_cases !== edges(offset + count) - edges(offset) ||
        data.metric !==
            ((practice && !matched) || task === "extract"
                ? "json_match"
                : "exact_match") ||
        (!practice &&
            task === "order_release" &&
            data.version !== "order-release-v1") ||
        (practice &&
            (data.version !== practiceVersion ||
                data.recipe?.varied_wording !== recipe.varied_wording ||
                data.recipe?.task !== task ||
                data.recipe.seed !== recipe.seed ||
                data.recipe.offset !== offset ||
                data.recipe.count !== count)) ||
        (matched
            ? !validOrderGroups(data.rows) ||
              data.labels?.ship !== count / 4 ||
              data.labels?.hold !== (count * 3) / 4
            : new Set(data.rows.map((r) => r.group)).size !== count) ||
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
