import { expect, it } from "vitest";
import { trainedModel } from "#lib/features/models/testing/fixtures.ts";
import {
    managedRun,
    servableRun,
} from "#lib/features/training/testing/fixtures.ts";
import { workIndex } from "./work-search.ts";
import { searchWorkspace } from "./search.ts";

const empty = { plans: [], workspace: null, corrections: [], capabilities: [] };

it("finds a single saved model by name, method, base or ID before the Models page has loaded", () => {
    const run = servableRun();
    run.request.name = "harbor-rl";
    run.request.model = "qwen3-06b-harbor";
    run.request.recipe.method = "grpo_env";
    const session = { ...run, id: "f".repeat(32), serving_from: run.id };
    const recheck = {
        ...run,
        id: "b".repeat(32),
        evaluation_only: "base" as const,
    };
    const work = workIndex([run, session, recheck], []);
    expect(
        searchWorkspace(empty, "", work).some((r) => r.action === "model"),
    ).toBe(false);
    for (const text of [
        "Harbor RL",
        "harbor-rl",
        "GRPO_ENV",
        "Qwen3 06b",
        run.id.toUpperCase(),
    ]) {
        expect(searchWorkspace(empty, text, work)).toMatchObject([
            {
                id: run.id,
                name: "harbor-rl",
                action: "model",
                subtitle: "qwen3-06b-harbor · Harbor RL · LoRA",
            },
        ]);
    }
});

it("finds the run or its saved model by the original submission UUID", () => {
    const uuid = "12345678-A345-4E12-A321-212345678901";
    const id = "12345678a3454e12a321212345678901";
    for (const run of [managedRun(), servableRun()]) {
        const work = workIndex([{ ...run, id }], []);
        expect(searchWorkspace(empty, uuid, work)).toMatchObject([{ id }]);
    }
});

it("merges inventory with runs, keeps generated endpoints searchable, and separates identically named models", () => {
    const run = servableRun();
    const a = {
        ...trainedModel(),
        name: "harbor-sft",
        created_at: run.created_at,
    };
    const b = {
        ...trainedModel("b"),
        name: a.name,
        created_at: "2026-12-09T02:00:00Z",
    };
    const c = { ...trainedModel("c"), name: "managed-" + "c".repeat(32) };
    const work = workIndex([run], [a, b, c]);
    expect(work).toHaveLength(3);
    const matches = searchWorkspace(empty, a.name, work);
    expect(matches).toHaveLength(2);
    expect(matches[0].type).not.toBe(matches[1].type);
    const result = searchWorkspace(empty, c.name, work);
    expect(result).toMatchObject([{ id: c.id, name: "tiny", action: "model" }]);
    expect(result[0].subtitle).not.toContain(c.id);
    expect(searchWorkspace(empty, "approved-records", work)).toHaveLength(3);
});

it("retains exact matches ahead of shared base model substrings and keeps timestamp ties distinct", () => {
    const same = Array.from({ length: 15 }, (_, i) => ({
        ...managedRun(),
        id: String(i).padStart(32, "0"),
    }));
    const exact = managedRun();
    exact.request.name = "tiny";
    const index = workIndex([...same, exact], []);
    const results = searchWorkspace(empty, "tiny", index);
    expect(results).toHaveLength(12);
    expect(results[0]).toMatchObject({
        action: "run",
        id: exact.id,
        name: "tiny",
    });
    expect(new Set(results.map((r) => r.type)).size).toBe(12);
});
