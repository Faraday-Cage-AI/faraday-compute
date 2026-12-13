import { afterEach, describe, expect, it, vi } from "vitest";
import { createHarness } from "#lib/test/studio-harness.ts";
import {
    agreedSuggestions,
    buildBody,
    buildableSnapshots,
    clearDataFilters,
    dataProjects,
    importBody,
    importTooLarge,
    matchingData,
    readSourceFile,
    recordTotal,
    selectDataTab,
    sharedFields,
    sourceTypeLabel,
    splitCounts,
} from "./logic.ts";
import { dataset, preview, snapshot } from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const workspace = {
    tenant: "synthetic",
    errors: [],
    artifacts: [
        snapshot(),
        snapshot({ id: "b".repeat(64), name: "invoices", project: "finance" }),
        snapshot({ id: "c".repeat(64), name: "traces", source_kind: null }),
        dataset(),
    ],
};

describe("data lists", () => {
    it("matches name, project and ID, then the project filter", () => {
        expect(
            matchingData(workspace, "snapshots", "", "").map((a) => a.name),
        ).toEqual(["orders", "invoices", "traces"]);
        expect(
            matchingData(workspace, "snapshots", "FINANCE", "").map(
                (a) => a.name,
            ),
        ).toEqual(["invoices"]);
        expect(
            matchingData(workspace, "snapshots", "bbbb", "").map((a) => a.name),
        ).toEqual(["invoices"]);
        expect(matchingData(workspace, "snapshots", "", "ops")).toHaveLength(2);
        expect(matchingData(workspace, "datasets", "", "finance")).toEqual([]);
    });

    it("lists each project once, sorted, keeping a chosen project", () => {
        expect(dataProjects(workspace)).toEqual(["finance", "ops"]);
        expect(dataProjects(workspace, "missing")).toEqual([
            "finance",
            "missing",
            "ops",
        ]);
        expect(dataProjects(null)).toEqual([]);
    });

    it("switching tabs clears the text filter and ignores unknown tabs", () => {
        const { studio } = createHarness();
        studio.filter = "orders";
        studio.consoleLists.data.project = "ops";
        selectDataTab(studio, "datasets");
        expect(studio.dataTab).toBe("datasets");
        expect(studio.filter).toBe("");
        expect(studio.consoleLists.data.project).toBe("ops");
        selectDataTab(studio, "invalid");
        expect(studio.dataTab).toBe("datasets");

        studio.filter = "x";
        clearDataFilters(studio);
        expect(studio.filter).toBe("");
        expect(studio.consoleLists.data.project).toBe("");
    });

    it("formats types, record totals and split counts", () => {
        expect(sourceTypeLabel("erp_csv")).toBe("CSV");
        expect(sourceTypeLabel(undefined)).toBe("");
        expect(recordTotal({ records: 4 })).toBe(4);
        expect(recordTotal(undefined)).toBe(0);
        expect(splitCounts({ train: 3, dev: 1, test: 2 })).toBe("3 / 1 / 2");
    });

    it("only imported JSONL and CSV sources can build datasets", () => {
        expect(buildableSnapshots(workspace).map((a) => a.name)).toEqual([
            "orders",
            "invoices",
        ]);
    });
});

describe("build mappings", () => {
    it("keeps fields every source has and suggestions they agree on", () => {
        const other = preview({
            fields: [
                { path: "input", types: ["string"] },
                { path: "expected", types: ["object"] },
                { path: "entity", types: ["string"] },
            ],
            suggestions: {
                input_field: "input",
                target_field: "expected",
                group_field: "entity",
                metric: "json_match",
            },
        });
        expect(sharedFields([preview(), other]).map((f) => f.path)).toEqual([
            "input",
            "expected",
            "entity",
        ]);
        expect(agreedSuggestions([preview(), other])).toEqual({
            input_field: "input",
            target_field: "expected",
            group_field: "entity",
            rejected_field: "",
            metric: "",
        });
    });

    it("leaves ambiguous or missing fields blank", () => {
        const ambiguous = preview({ suggestions: { input_field: "input" } });
        expect(agreedSuggestions([ambiguous])).toMatchObject({
            input_field: "input",
            target_field: "",
            group_field: "",
        });
        expect(agreedSuggestions([])).toMatchObject({ input_field: "" });
        expect(sharedFields([])).toEqual([]);
    });

    it("sends the optional rejected field only when set, with numeric fractions", () => {
        const values = {
            name: "evals",
            snapshot_ids: ["a"],
            input_field: "input",
            target_field: "expected",
            group_field: "entity",
            rejected_field: "  ",
            metric: "json_match",
            train_fraction: 0.7,
            dev_fraction: "0.1",
            split_seed: "s",
        };
        expect(buildBody(values)).toEqual({
            name: "evals",
            snapshot_ids: ["a"],
            input_field: "input",
            target_field: "expected",
            group_field: "entity",
            metric: "json_match",
            train_fraction: 0.7,
            dev_fraction: 0.1,
            split_seed: "s",
        });
        expect(
            buildBody({ ...values, rejected_field: " rejected " }),
        ).toMatchObject({ rejected_field: "rejected" });
        expect(() => buildBody({ ...values, snapshot_ids: [] })).toThrow(
            "Select at least one source snapshot.",
        );
    });
});

describe("imports", () => {
    it("splits lists and requires the explicit approval", () => {
        expect(
            importBody({
                name: "orders",
                project: "ops",
                kind: "erp_csv",
                id_field: "id",
                content: "id\n1",
                include_fields: "input, expected,,",
                evidence_kind: "customer",
                approved_by: "Ada",
                rights_ref: "agreement-7",
                principals: "ops, data-owner",
                approved: true,
            }),
        ).toEqual({
            name: "orders",
            project: "ops",
            kind: "erp_csv",
            id_field: "id",
            content: "id\n1",
            include_fields: ["input", "expected"],
            evidence_kind: "customer",
            approved_by: "Ada",
            rights_ref: "agreement-7",
            principals: ["ops", "data-owner"],
            approved_for_training_and_evaluation: true,
        });
        expect(importBody({}).approved_for_training_and_evaluation).toBe(false);
        expect(importBody({}).include_fields).toEqual([]);
    });

    it("rejects content over 1 MiB and requests over 2 MiB", () => {
        expect(importTooLarge({ content: "a".repeat(1048576) })).toBe("");
        expect(importTooLarge({ content: "a".repeat(1048577) })).toBe(
            "Records must be at most 1 MiB. Use the CLI for larger exports.",
        );
        // Three-byte characters fit the character limit but not the request limit.
        expect(importTooLarge({ content: "€".repeat(1000000) })).toBe(
            "The import request is larger than 2 MiB. Use the CLI for larger exports.",
        );
    });

    it("reads files up to 1 MiB and takes the format from the name", async () => {
        const csv = Object.assign(new Blob(["id,input\n1,a"]), {
            name: "Orders.CSV",
        });
        expect(await readSourceFile(csv)).toEqual({
            content: "id,input\n1,a",
            kind: "erp_csv",
        });
        const jsonl = Object.assign(new Blob(['{"id":1}']), {
            name: "orders.jsonl",
        });
        expect((await readSourceFile(jsonl)).kind).toBe("erp_jsonl");
        const large = Object.assign(new Blob(["a".repeat(1048577)]), {
            name: "big.jsonl",
        });
        await expect(readSourceFile(large)).rejects.toThrow(
            "Choose a file up to 1 MiB. Use the CLI for larger exports.",
        );
    });
});
