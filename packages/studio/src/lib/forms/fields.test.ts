import { describe, expect, it } from "vitest";
import {
    confirmation,
    reviewerField,
    scopeField,
    slugField,
} from "#lib/forms/index.ts";

describe("field factories", () => {
    it("build a required slug field", () => {
        expect(slugField("name", "Name")).toEqual({
            name: "name",
            label: "Name",
            value: "",
            required: true,
            pattern: "[a-z][a-z0-9-]{0,62}",
        });
        expect(slugField("id", "ID", "plant-a").value).toBe("plant-a");
    });

    it("define the scope and reviewer fields", () => {
        expect(scopeField).toEqual({
            name: "scope",
            label: "Scope",
            type: "json",
            value: {},
            required: true,
            hint: 'Explicit key/value pairs, for example {"site":"plant-a"}. No wildcards.',
        });
        expect(reviewerField).toEqual({
            name: "reviewer",
            label: "Reviewer",
            required: true,
            maxLength: 160,
        });
    });

    it("build a required confirmation checkbox", () => {
        expect(confirmation("I understand")).toEqual({
            name: "confirmed",
            label: "I understand",
            type: "checkbox",
            required: true,
        });
    });
});
