import { describe, expect, it } from "vitest";
import { legacyPagePath, pageForRoute, pages } from "./navigation.ts";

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
});

describe("old #page links", () => {
    it("open the matching page", () => {
        for (const page of pages)
            expect(legacyPagePath(`#${page.id}`)).toBe(page.path);
        expect(legacyPagePath("#traces")).toBe("/traces");
    });

    it("open Overview for unknown names and are ignored without a name", () => {
        expect(legacyPagePath("#unknown")).toBe("/");
        expect(legacyPagePath("#")).toBeNull();
        expect(legacyPagePath("")).toBeNull();
    });
});
