import { describe, expect, it } from "vitest";
import { legacyPageRoute, pageForRoute, pages } from "./navigation.ts";

describe("Studio pages", () => {
    it("keep the original sidebar order", () => {
        expect(pages.map((page) => page.label)).toEqual([
            "Overview",
            "Training",
            "Models",
            "Inference",
            "Data",
            "Trace inbox",
            "Environments",
            "Evaluations",
            "Reviews",
            "Budgets",
            "Billing",
            "Deployment",
            "Developer tools",
        ]);
    });

    it("are found by route id", () => {
        expect(pageForRoute("/")?.label).toBe("Overview");
        expect(pageForRoute("/evals")?.label).toBe("Evaluations");
        expect(pageForRoute("/nope")).toBeUndefined();
        expect(pageForRoute(null)).toBeUndefined();
    });

    it("ignore route groups in route ids", () => {
        expect(pageForRoute("/(app)")?.label).toBe("Overview");
        expect(pageForRoute("/(app)/training")?.label).toBe("Training");
        expect(pageForRoute("/chat")).toBeUndefined();
    });
});

describe("old #page links", () => {
    it("open the matching page", () => {
        for (const page of pages)
            expect(legacyPageRoute(`#${page.id}`)).toBe(page.route);
        expect(legacyPageRoute("#traces")).toBe("/(app)/traces");
    });

    it("open Overview for unknown names and are ignored without a name", () => {
        expect(legacyPageRoute("#unknown")).toBe("/(app)");
        expect(legacyPageRoute("#")).toBeNull();
        expect(legacyPageRoute("")).toBeNull();
    });
});
