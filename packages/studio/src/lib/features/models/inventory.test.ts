import { afterEach, describe, expect, it, vi } from "vitest";
import { createHarness, response } from "#lib/test/studio-harness.ts";
import { refreshModelInventory } from "./inventory.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const model = (id: string) => ({
    id: id.repeat(32),
    name: `Model ${id}`,
    source: {},
    access: { allowed: true },
    serving: { available: false },
});

describe("refreshModelInventory", () => {
    it("loads, appends without duplicates and keeps the list when a refresh fails", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        studio.modelInventory.query = " llama ";
        h.route = async (path) =>
            response(200, {
                items: path.includes("before=")
                    ? [model("a"), model("b")]
                    : [model("a")],
                errors: [],
                query: "llama",
                next_cursor: path.includes("before=") ? null : 7,
                checked_at: 1,
            });
        await refreshModelInventory(studio);
        expect(h.calls[0].path).toBe("/v1/trained-models?limit=50&query=llama");
        expect(studio.modelInventory.items.map((m) => m.name)).toEqual([
            "Model a",
        ]);
        await refreshModelInventory(studio, true);
        expect(h.calls[1].path).toBe(
            "/v1/trained-models?limit=50&query=llama&before=7",
        );
        expect(studio.modelInventory.items.map((m) => m.name)).toEqual([
            "Model a",
            "Model b",
        ]);
        expect(studio.modelInventory.next_cursor).toBeNull();
        await refreshModelInventory(studio, true);
        expect(h.calls).toHaveLength(2);

        h.route = async () => response(200, { items: [{ id: "bad" }] });
        await refreshModelInventory(studio);
        expect(studio.modelInventory.error).toBe(
            "Refresh failed. Showing the last saved list; open a model to check its current status.",
        );
        expect(studio.modelInventory.loading).toBe(false);
        expect(studio.modelInventory.items).toHaveLength(2);
    });

    it("reports an empty failed load and ignores a reply after disconnect", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        h.route = async () => response(500, {});
        await refreshModelInventory(studio);
        expect(studio.modelInventory.error).toBe(
            "Models could not be loaded. Refresh to try again.",
        );

        h.route = async () =>
            response(200, {
                items: [model("c")],
                errors: [],
                query: "",
                next_cursor: null,
            });
        const loading = refreshModelInventory(studio);
        studio.disconnect(false);
        await loading;
        expect(studio.modelInventory.items).toEqual([]);
        expect(studio.modelInventory.loading).toBe(false);
    });
});
