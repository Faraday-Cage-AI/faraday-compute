import { describe, expect, it } from "vitest";
import { managedRun } from "./testing/fixtures.ts";
import { readyFor, savedDraft } from "./testing/draft-fixtures.ts";
import {
    acceptsDataset,
    draftCommands,
    needsDataset,
    draftEventLink,
    draftFilterText,
    draftMethodName,
    draftNextStep,
    draftRunsView,
    preparedFits,
    preparedLabel,
    preparedSources,
    startingSpec,
} from "./drafts.ts";

const environment = {
    id: "e9v1r0n0001",
    name: "triage-flow",
    counts: { train: 3 },
    evidence_kind: "synthetic",
    files: { "train.grpo.jsonl": "e" },
};
const dataset = {
    kind: "datasets",
    id: "da7a5e70001",
    name: "support-tickets-large-set",
    counts: { train: 12 },
    evidence_kind: "customer",
    files: { "train.sft.jsonl": "s", "train.dpo.jsonl": "p" },
};
const inputs = {
    workspace: { artifacts: [dataset, { kind: "snapshots", id: "x" }] },
    environments: { items: [environment] },
};

describe("learning drafts", () => {
    it("matches only empty drafts to a compatible dataset file", () => {
        const [data, env] = preparedSources(inputs);
        const empty = (method: string) =>
            savedDraft({
                source: null,
                spec: { name: "support", method, source: null },
            });
        for (const method of ["sft", "dpo", "reward"]) {
            const d = empty(method);
            expect(needsDataset(d)).toBe(true);
            expect(acceptsDataset(d, data)).toBe(true);
            expect(acceptsDataset(d, env)).toBe(false);
        }
        expect(acceptsDataset(empty("grpo"), data)).toBe(false);
        expect(
            acceptsDataset(empty("grpo"), {
                ...data,
                files: { "train.rl.jsonl": "sha" },
            }),
        ).toBe(true);
        for (const method of ["sft_env", "grpo_env", "unknown"]) {
            expect(needsDataset(empty(method))).toBe(false);
        }
        expect(needsDataset(savedDraft())).toBe(false);
        expect(needsDataset(savedDraft({ source: null }))).toBe(false);
        expect(
            acceptsDataset(empty("dpo"), {
                ...data,
                files: { "train.sft.jsonl": "sha" },
            }),
        ).toBe(false);
    });

    it("lists runs from earlier revisions and enables a run only when ready, current and not pending", () => {
        const d = savedDraft();
        const run = {
            ...managedRun(),
            learning_draft: {
                id: d.id,
                digest: "old",
                revision: 1,
                name: "x",
            },
        };
        const view = draftRunsView(d, readyFor(d, { items: [run] }), false);
        expect(view.runs).toEqual([{ run, revision: "1", earlier: true }]);
        expect(view.canStart).toBe(true);
        expect(
            draftRunsView(d, readyFor(d, { digest: "old" }), false),
        ).toMatchObject({
            current: false,
            canStart: false,
            blockers: [
                "This draft changed. Reopen it to review the latest choices.",
            ],
        });
        expect(
            draftRunsView(
                d,
                readyFor(d, { ready: false, blockers: ["Choose data"] }),
                false,
            ).canStart,
        ).toBe(false);
        expect(draftRunsView(d, readyFor(d), true).canStart).toBe(false);
    });

    it("names the next step, the method and what an event links to", () => {
        const d = savedDraft({ missing: ["Choose reviewed data"] });
        expect(draftNextStep(d, null)).toBe("Choose reviewed data");
        expect(draftNextStep(savedDraft(), null)).toBe("Set up compute");
        expect(
            draftNextStep(savedDraft(), { models: [], available: true }),
        ).toBe("Review training setup");
        expect(draftMethodName("dpo")).toBe("Preferences");
        expect(draftMethodName("custom")).toBe("custom");
        expect(draftFilterText(d)).toContain("support-learning sft tiny");
        const event = { at: "", action: "revised", actor: "a" };
        expect(draftEventLink({ ...event, detail: { run_id: "r1" } })).toEqual({
            kind: "run",
            id: "r1",
        });
        expect(draftEventLink({ ...event, detail: { revision: 2 } })).toEqual({
            kind: "text",
            text: "Revision 2",
        });
        expect(
            draftEventLink({ ...event, detail: { plan_id: "0123456789abc" } }),
        ).toEqual({ kind: "text", text: "Job 0123456789" });
        expect(draftCommands(d).split("\n")).toHaveLength(3);
    });

    it("offers only the data that has the method's file, and environments for workflows", () => {
        const sources = preparedSources(inputs);
        expect(sources.map((s) => [s.kind, s.id])).toEqual([
            ["datasets", "da7a5e70001"],
            ["environments", "e9v1r0n0001"],
        ]);
        const fits = (method: string) =>
            sources.filter((s) => preparedFits(s, method)).map((s) => s.id);
        expect(fits("sft")).toEqual(["da7a5e70001"]);
        expect(fits("reward")).toEqual(["da7a5e70001"]);
        expect(fits("grpo")).toEqual([]);
        expect(fits("sft_env")).toEqual(["e9v1r0n0001"]);
        expect(fits("grpo_env")).toEqual(["e9v1r0n0001"]);
    });

    it("adds the open environment and names a new draft after its data", () => {
        const opened = {
            ...inputs,
            environments: { items: [] },
            selected: {
                type: "environment",
                id: environment.id,
                record: {
                    ...environment,
                    name: undefined,
                    spec: { name: "opened" },
                },
            },
        };
        expect(
            preparedSources(opened, environment.id).map((s) => s.name),
        ).toEqual(["support-tickets-large-set", "opened"]);
        expect(preparedSources(opened, "other")).toHaveLength(1);
        expect(
            startingSpec(null, preparedSources(inputs), dataset.id, "dpo"),
        ).toEqual({
            name: "support-tickets-larg",
            method: "dpo",
            source: { kind: "datasets", id: dataset.id },
            model_choice: null,
            max_steps: 100,
        });
        const previous = savedDraft();
        expect(startingSpec(previous, [], "", "sft")).toBe(previous.spec);
    });
});

it("distinguishes a dataset from the environment saved under the same name", () => {
    const [s] = preparedSources(inputs);
    const other = { ...s, id: "abcdef123456", kind: "environments" as const };
    expect(preparedLabel(s)).toContain("Dataset · da7a5e7000");
    expect(preparedLabel(other)).toContain("Environment · abcdef1234");
    expect(preparedLabel(s)).not.toBe(preparedLabel({ ...s, id: other.id }));
});
