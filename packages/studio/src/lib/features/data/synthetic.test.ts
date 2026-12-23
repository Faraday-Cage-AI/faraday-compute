import { expect, it, vi } from "vitest";
import type { Studio } from "#lib/state/studio.svelte.ts";
import {
    matchedOrders,
    requestExamples,
    thresholdRecipe,
} from "./synthetic.ts";

const recipe = {
    task: "order_release",
    seed: 42,
    count: 12,
    pairs: true,
    varied_wording: true,
} as const;

function notes() {
    return {
        version: "order-notes-v1",
        recipe: { ...recipe, offset: 0 },
        evidence_kind: "synthetic",
        count: recipe.count,
        edge_cases: 6,
        model_requests: 0,
        metric: "exact_match",
        labels: { ship: 3, hold: 9 },
        rows: Array.from({ length: recipe.count }, (_, index) => ({
            group: String(Math.floor(index / 4)),
            row: index + 1,
            prompt: "Order note " + index,
            answer: index % 4 ? "hold" : "ship",
            rejected: index % 4 ? "ship" : "hold",
        })),
    };
}

it("keeps paired worksheets separate from matched order groups", async () => {
    expect(
        matchedOrders({
            ...thresholdRecipe,
            task: "order_release",
            pairs: true,
        }),
    ).toBe(false);
    expect(matchedOrders(recipe)).toBe(true);
    const data = notes();
    const post = vi.fn().mockResolvedValue(data);
    const studio = { post } as unknown as Studio;
    await expect(requestExamples(studio, recipe)).resolves.toEqual(data);
    expect(post).toHaveBeenCalledWith("/v1/data/record-practice", data.recipe);
    await expect(
        requestExamples(studio, {
            task: "repair",
            count: 12,
            seed: 42,
            pairs: true,
        }),
    ).rejects.toThrow("Order fulfillment");
    expect(post).toHaveBeenCalledTimes(1);
});

it("rejects missing, identical and invalid alternatives and unexpected pairs", async () => {
    const data = notes();
    const studio = { post: async () => data } as unknown as Studio;
    await expect(
        requestExamples(studio, { ...recipe, pairs: undefined }),
    ).rejects.toThrow("incomplete");
    for (const rejected of ["", data.rows[0].answer, "other"]) {
        data.rows[0].rejected = rejected;
        await expect(requestExamples(studio, recipe)).rejects.toThrow(
            "incomplete",
        );
    }
});
