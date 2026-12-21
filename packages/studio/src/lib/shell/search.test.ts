import { describe, expect, it } from "vitest";
import { pages } from "#lib/navigation.ts";
import { searchGroups, searchWorkspace, type SearchSource } from "./search.ts";

const empty: SearchSource = {
    plans: [],
    workspace: null,
    corrections: [],
    capabilities: [],
};

const loaded: SearchSource = {
    plans: [{ id: "plan-1", spec: { name: "Ticket triage", kind: "sft" } }],
    workspace: {
        artifacts: [
            { id: "snap-1", name: "Inventory export", kind: "snapshots" },
            { id: "ds-1", name: "Workflow evals", kind: "datasets" },
        ],
    },
    corrections: [{ id: "corr-1", content: { lesson_key: "refund-policy" } }],
    capabilities: [{ id: "cap-1", content: { name: "Support", version: 3 } }],
};

describe("searchWorkspace", () => {
    it("lists every page first, then plans, data, corrections and lesson sets", () => {
        const results = searchWorkspace(loaded, "");
        expect(results.slice(0, pages.length)).toEqual(
            pages.map((page) => ({
                action: "page",
                id: page.id,
                name: page.label,
                type: "Page",
                route: page.route,
            })),
        );
        expect(results.slice(pages.length)).toEqual([
            {
                action: "plan",
                id: "plan-1",
                name: "Ticket triage",
                type: "sft plan",
            },
        ]);
        expect(results).toHaveLength(pages.length + 1);
    });

    it("labels each record type", () => {
        const results = searchWorkspace(loaded, "-1");
        expect(results).toEqual([
            {
                action: "plan",
                id: "plan-1",
                name: "Ticket triage",
                type: "sft plan",
            },
            {
                action: "artifact",
                id: "snap-1",
                name: "Inventory export",
                type: "snapshots",
                kind: "snapshots",
            },
            {
                action: "artifact",
                id: "ds-1",
                name: "Workflow evals",
                type: "datasets",
                kind: "datasets",
            },
            {
                action: "correction",
                id: "corr-1",
                name: "refund-policy",
                type: "Correction",
            },
            {
                action: "capability",
                id: "cap-1",
                name: "Support v3",
                type: "Lesson set",
            },
        ]);
    });

    it("matches IDs as well as names, ignoring case", () => {
        expect(searchWorkspace(loaded, "SNAP-1").map((r) => r.id)).toEqual([
            "snap-1",
        ]);
        expect(searchWorkspace(loaded, "inventory EXPORT")[0]?.id).toBe(
            "snap-1",
        );
        expect(searchWorkspace(loaded, "TRAIN").map((r) => r.name)).toEqual([
            "Training",
        ]);
        // Page IDs match too: "evals" is the Evaluations page.
        expect(searchWorkspace(empty, "evals").map((r) => r.name)).toEqual([
            "Evaluations",
        ]);
        expect(searchWorkspace(loaded, "no such record")).toEqual([]);
    });

    it("returns at most 12 results", () => {
        const plans = Array.from({ length: 30 }, (_, i) => ({
            id: `plan-${i}`,
            spec: { name: `Plan ${i}`, kind: "sft" },
        }));
        const results = searchWorkspace({ ...empty, plans }, "plan");
        expect(results).toHaveLength(12);
        expect(results[0]?.id).toBe("plan-0");
        expect(results[11]?.id).toBe("plan-11");
    });

    it("falls back to the ID for missing names and skips records without one", () => {
        const results = searchWorkspace(
            {
                plans: [{ id: "plan-q" }, { spec: { name: "No ID q" } }, null],
                workspace: { artifacts: [{ id: "art-q" }, "broken"] },
                corrections: [{ id: "corr-q", content: null }],
                capabilities: [
                    { id: "cap-q" },
                    { id: "cap-y", content: { name: "Only name q" } },
                ],
            },
            "q",
        );
        expect(results).toEqual([
            { action: "plan", id: "plan-q", name: "plan-q", type: "Plan" },
            {
                action: "artifact",
                id: "art-q",
                name: "art-q",
                type: "Artifact",
                kind: "",
            },
            {
                action: "correction",
                id: "corr-q",
                name: "corr-q",
                type: "Correction",
            },
            {
                action: "capability",
                id: "cap-q",
                name: "cap-q",
                type: "Lesson set",
            },
            {
                action: "capability",
                id: "cap-y",
                name: "Only name q",
                type: "Lesson set",
            },
        ]);
    });

    it("offers an explicit lookup for an unmatched full run ID without claiming a match", () => {
        const dashed = "12345678-1111-4444-aaaa-123456789abc";
        const id = dashed.replaceAll("-", "");
        for (const query of [dashed, id, " " + dashed.toUpperCase() + " "]) {
            expect(searchWorkspace(empty, query)).toEqual([
                { action: "run", name: "Look up run by ID", id, type: "" },
            ]);
        }
        for (const value of [
            id.slice(1),
            dashed + "/stop",
            "0-" + id.slice(1),
            "x".repeat(32),
        ]) {
            expect(searchWorkspace(empty, value)).toEqual([]);
        }
        expect(searchWorkspace(empty, id, [], 0)).toEqual([]);
    });

    it("names a heading for every action in result order", () => {
        expect(searchGroups.map((group) => group.heading)).toEqual([
            "Pages",
            "Trained models",
            "Training runs",
            "Plans",
            "Data",
            "Corrections",
            "Lesson sets",
        ]);
    });
});

it("keeps long identifiers searchable without using them as labels", () => {
    const id = "managed-" + "1".repeat(26) + "ca019f";
    const uuid = "00000000-1111-2222-3333-444444a134ef";
    const source = {
        ...empty,
        plans: [{ id }],
        workspace: {
            artifacts: [
                { id: uuid, name: uuid },
                { id: "csv", name: "shipment-2026.csv" },
                { id: "release", name: "baseline-0123456789abcdef" },
            ],
        },
    };
    expect(searchWorkspace(source, "  " + id + "  ")).toMatchObject([
        { id, name: "Plan · CA019F" },
    ]);
    expect(searchWorkspace(source, uuid)).toMatchObject([
        { id: uuid, name: "Data file · A134EF" },
    ]);
    expect(searchWorkspace(source, "shipment")[0]?.name).toBe(
        "shipment-2026.csv",
    );
    expect(searchWorkspace(source, "release")[0]?.name).toBe(
        "baseline-0123456789abcdef",
    );
});
