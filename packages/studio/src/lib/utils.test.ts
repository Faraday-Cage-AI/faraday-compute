import { describe, expect, it } from "vitest";
import { cn } from "#lib/utils.ts";

describe("cn", () => {
    it("joins classes and resolves Tailwind conflicts", () => {
        expect(cn("px-2", false, ["py-1", { hidden: true, flex: false }])).toBe(
            "px-2 py-1 hidden",
        );
        expect(cn("px-2 text-sm", "px-4")).toBe("text-sm px-4");
    });
});
