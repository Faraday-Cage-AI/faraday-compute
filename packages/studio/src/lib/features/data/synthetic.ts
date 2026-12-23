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
    wording_test?: { count: number; style: "fields" | "stock_request" };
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
    pairs?: true;
};
export type PracticeSet = { recipe: PracticeRecipe | Recipe; data: Generated };
function isPractice(recipe: Recipe | PracticeRecipe): recipe is PracticeRecipe {
    return !("edge_percent" in recipe);
}
export function matchedOrders(recipe: Recipe | PracticeRecipe | undefined) {
    return recipe?.task === "order_release" && isPractice(recipe);
}
export const thresholdRecipe: Recipe = {
    task: "compare",
    left: "Score",
    right: "Minimum",
    yes: "pass",
    no: "review",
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
    wording_test?: {
        seed: number;
        count: number;
        shares_test_group: boolean;
        first_test_row: number;
        last_test_row: number;
        counts: { train: number; dev: number; test: number };
    };
};

function validWording(
    recipe: Recipe,
    data: Generated & { version?: string; recipe?: Record<string, unknown> },
) {
    const extra = recipe.wording_test;
    const test = data.wording_test;
    if (
        !extra ||
        !test ||
        !test.counts ||
        data.version !== "numeric-wording-v1"
    )
        return false;
    const echoed = data.recipe?.wording_test as Recipe["wording_test"];
    const base = data.rows.slice(0, recipe.count);
    const added = data.rows.slice(recipe.count);
    const groups = new Set(base.map((r) => r.group));
    const reserved = added[0]?.group;
    return (
        test.count === extra.count &&
        test.seed === recipe.seed + 1 &&
        echoed?.style === extra.style &&
        echoed.count === extra.count &&
        data.recipe?.offset === 0 &&
        Object.entries(recipe).every(
            ([k, v]) => k === "wording_test" || data.recipe?.[k] === v,
        ) &&
        Object.values(test.counts).every((n) => Number.isInteger(n) && n > 0) &&
        test.counts.train + test.counts.dev + test.counts.test === data.count &&
        test.first_test_row > 1 &&
        test.first_test_row + test.count - 1 === test.last_test_row &&
        test.last_test_row === test.counts.test &&
        groups.size === recipe.count &&
        groups.has(reserved) === test.shares_test_group &&
        added.every((r) => r.group === reserved) &&
        new Set(data.rows.map((r) => r.prompt)).size === data.count &&
        [recipe.yes, recipe.no].every(
            (label) =>
                added.filter((r) => r.answer === label).length ===
                test.count / 2,
        )
    );
}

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
    const practice = isPractice(recipe);
    const matched = matchedOrders(recipe);
    const notes = practice && recipe.varied_wording === true;
    const practiceVersion = notes
        ? "order-notes-v1"
        : matched
          ? "order-checks-v1"
          : "record-practice-v1";
    const edge_percent = practice ? 50 : recipe.edge_percent;
    const pairs = recipe.pairs === true;
    if (practice && pairs && !matched)
        throw new Error("Choose stock and QA decisions for paired practice.");
    const extra = !practice ? (recipe.wording_test?.count ?? 0) : 0;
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
        data.count !== count + extra ||
        data.rows?.length !== count + extra ||
        (!extra && data.wording_test !== undefined) ||
        (!extra &&
            !practice &&
            recipe.input_format &&
            (data.version !==
                (recipe.input_format === "json"
                    ? "numeric-json-v1"
                    : "numeric-v1") ||
                data.recipe?.offset !== offset ||
                !Object.entries(recipe).every(
                    ([k, v]) => data.recipe?.[k] === v,
                ))) ||
        data.edge_cases !==
            edges(offset + count) - edges(offset) + (extra * 2) / 3 ||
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
                data.recipe?.pairs !== recipe.pairs ||
                data.recipe?.task !== task ||
                data.recipe.seed !== recipe.seed ||
                data.recipe.offset !== offset ||
                data.recipe.count !== count)) ||
        (extra && !practice
            ? !validWording(recipe, data)
            : matched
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
                !!r.rejected !== pairs ||
                (matched &&
                    pairs &&
                    r.rejected !== (r.answer === "ship" ? "hold" : "ship")),
        )
    )
        throw new Error("The preview is incomplete. Try again.");
    return data;
}
