import { describe, expect, it } from "vitest";
import {
    firstInvalidField,
    formatIssues,
    issueFieldName,
    issueLabel,
    type FieldSpec,
} from "#lib/forms/index.ts";

describe("issueFieldName", () => {
    it("drops body and joins the rest with dots", () => {
        expect(issueFieldName(["body", "compute_budget", "max_cost"])).toBe(
            "compute_budget.max_cost",
        );
        expect(issueFieldName(["body", "items", 0, "name"])).toBe(
            "items.0.name",
        );
        expect(issueFieldName([])).toBe("");
    });

    it("maps any managed-run source location to source", () => {
        expect(
            issueFieldName(["body", "source", "dataset_id"], "managed-run"),
        ).toBe("source");
        expect(issueFieldName(["body", "source", "dataset_id"])).toBe(
            "source.dataset_id",
        );
        expect(issueFieldName(["body", "model"], "managed-run")).toBe("model");
    });

    it("uses the last part of a trace-credential capture location", () => {
        expect(
            issueFieldName(
                ["body", "capture", "consent", "retention_days"],
                "trace-credential",
            ),
        ).toBe("retention_days");
        expect(
            issueFieldName(
                ["body", "capture", "fields", 2],
                "trace-credential",
            ),
        ).toBe("2");
        expect(issueFieldName(["body", "name"], "trace-credential")).toBe(
            "name",
        );
    });

    it("names provider-setup targets by field and index", () => {
        expect(
            issueFieldName(["body", "targets", 1, "model"], "provider-setup"),
        ).toBe("model_1");
        expect(issueFieldName(["body", "targets", 1, "model"])).toBe(
            "targets.1.model",
        );
        expect(issueFieldName(["body", "name"], "provider-setup")).toBe("name");
    });
});

const fields: FieldSpec[] = [
    { name: "name", label: "  Name  ", required: true },
    {
        name: "compute_budget.max_cost",
        label: "Maximum cost",
        group: "Compute budget",
        advanced: true,
    },
    {
        name: "models",
        label: "Models",
        type: "choices",
        options: [
            { value: "a", label: "Model A" },
            { value: "b", label: "Model B" },
        ],
    },
    {
        name: "single",
        label: "Single",
        type: "choices",
        options: [{ value: "a", label: "Only option" }],
    },
    { name: "blank", label: "   " },
    { name: "source", label: "Dataset", required: true },
];

describe("issueLabel", () => {
    it("uses the field label", () => {
        expect(issueLabel(["body", "name"], fields)).toBe("Name");
    });

    it("puts the group before the label", () => {
        expect(issueLabel(["body", "compute_budget", "max_cost"], fields)).toBe(
            "Compute budget · Maximum cost",
        );
    });

    it("falls back to the location for choices with several options", () => {
        expect(issueLabel(["body", "models"], fields)).toBe("body → models");
        expect(issueLabel(["body", "models", 0], fields)).toBe(
            "body → models → 1",
        );
    });

    it("uses the legend and option label for a single-option choice", () => {
        expect(issueLabel(["body", "single"], fields)).toBe(
            "Single · Only option",
        );
    });

    it("falls back to the location for unknown or unlabeled fields", () => {
        expect(issueLabel(["body", "targets", 0, "max_cost"], fields)).toBe(
            "body → targets → 1 → max cost",
        );
        expect(issueLabel(["body", "blank"], fields)).toBe("body → blank");
        expect(issueLabel(["query", "page_size"], [])).toBe(
            "query → page size",
        );
    });

    it("says Configuration for an empty location", () => {
        expect(issueLabel([], fields)).toBe("Configuration");
    });

    it("follows the form kind", () => {
        expect(issueLabel(["body", "source", "id"], fields)).toBe(
            "body → source → id",
        );
        expect(
            issueLabel(["body", "source", "id"], fields, "managed-run"),
        ).toBe("Dataset");
    });
});

describe("formatIssues", () => {
    it("puts one labeled message on each line", () => {
        expect(
            formatIssues(
                [
                    { loc: ["body", "name"], msg: "Field required" },
                    { loc: [], msg: "Invalid configuration" },
                ],
                fields,
            ),
        ).toBe("Name: Field required\nConfiguration: Invalid configuration");
        expect(formatIssues([], fields)).toBe("");
    });
});

describe("firstInvalidField", () => {
    it("skips missing and disabled fields", () => {
        expect(
            firstInvalidField(
                [
                    { loc: ["body", "unknown"], msg: "x" },
                    { loc: ["body", "name"], msg: "x" },
                    { loc: ["body", "compute_budget", "max_cost"], msg: "x" },
                ],
                fields,
                undefined,
                (name) => name === "name",
            ),
        ).toEqual({ name: "compute_budget.max_cost", advanced: true });
    });

    it("skips hidden and disabled fields", () => {
        const issues = [
            { loc: ["body", "name"], msg: "x" },
            { loc: ["body", "source"], msg: "x" },
            { loc: ["body", "blank"], msg: "x" },
        ];
        const patched = fields.map((f) =>
            f.name === "name"
                ? { ...f, hidden: true }
                : f.name === "source"
                  ? { ...f, disabled: true }
                  : f,
        );
        expect(firstInvalidField(issues, patched)).toEqual({
            name: "blank",
            advanced: false,
        });
    });

    it("reports a named section as advanced", () => {
        expect(
            firstInvalidField(
                [{ loc: ["body", "t"], msg: "x" }],
                [{ name: "t", label: "T", group: "G", advanced: "Options" }],
            ),
        ).toEqual({ name: "t", advanced: true });
    });

    it("reports regular fields as not advanced", () => {
        expect(
            firstInvalidField([{ loc: ["body", "name"], msg: "x" }], fields),
        ).toEqual({ name: "name", advanced: false });
    });

    it("follows the form kind", () => {
        const issues = [{ loc: ["body", "source", "id"], msg: "x" }];
        expect(firstInvalidField(issues, fields)).toBeNull();
        expect(firstInvalidField(issues, fields, "managed-run")).toEqual({
            name: "source",
            advanced: false,
        });
    });

    it("is null when nothing matches", () => {
        expect(firstInvalidField([], fields)).toBeNull();
        expect(
            firstInvalidField(
                [{ loc: ["body", "name"], msg: "x" }],
                fields,
                undefined,
                () => true,
            ),
        ).toBeNull();
    });
});
