import { describe, expect, it } from "vitest";
import {
    detailViews,
    mergeDetailViews,
    type DetailViewLoader,
} from "./detail-views.ts";

const loader = (): DetailViewLoader => () =>
    import("./testing/detail-view-double.svelte");

describe("mergeDetailViews", () => {
    it("joins feature registries by view name", () => {
        const plan = loader();
        const artifact = loader();
        expect(mergeDetailViews([{ plan }, { artifact }, {}])).toEqual({
            plan,
            artifact,
        });
    });

    it("refuses a view name that two features register", () => {
        expect(() =>
            mergeDetailViews([{ plan: loader() }, { plan: loader() }]),
        ).toThrow('Detail view "plan" is registered twice.');
    });

    it("treats inherited object keys as ordinary view names", () => {
        const view = loader();
        expect(mergeDetailViews([{ constructor: view }])).toEqual({
            constructor: view,
        });
    });
});

it("merges every feature's views without a duplicate name", () => {
    // Importing the module ran the merge, which throws on a duplicate.
    expect(
        Object.values(detailViews).every((view) => typeof view === "function"),
    ).toBe(true);
});
