import { expect, it } from "vitest";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import {
    alias,
    aliasesOf,
    budget,
    endpoint,
} from "./playground/testing/fixtures.ts";
import { modelChoices, modelLabels } from "./model-labels.ts";
import { matchingCatalogEntries } from "./catalog/catalog.ts";

const id = "31ab9001" + "d".repeat(24);
const name = "managed-" + id;
const session = endpoint(name, { model: name, aws: { service: "sagemaker" } });

it("uses the saved training name for a restarted session, including after deregistration", () => {
    const { studio } = connectHarness(createHarness());
    studio.managed.items = [
        {
            id: "parent",
            phase: "stopped",
            request: {
                name: "Order review",
                model: "Qwen3-8B",
                recipe: { method: "sft" },
            },
        },
        { id, phase: "serving", serving_from: "parent" },
    ];
    studio.endpoints = [session];
    expect(modelChoices(studio)[0]).toMatchObject({
        name,
        title: "Order review",
        detail: "Qwen3-8B · AWS SageMaker · #31ab9001",
        reason: "",
    });
    for (const term of ["Qwen3-8B", name, "order review", "sagemaker"])
        expect(matchingCatalogEntries(studio, term).map((e) => e.name)).toEqual(
            [name],
        );
    studio.endpoints = [];
    expect(modelLabels(studio)(name)).toBe("Order review · #31ab9001");
});

it("falls back to an enabled alias and disambiguates names with matching prefixes", () => {
    const other = name.slice(0, -1) + "a";
    const catalog = {
        endpoints: [session, endpoint(other, { model: other })],
        inferenceAliases: aliasesOf([
            alias("Old", session, { enabled: false }),
            alias("Orders", session),
        ]),
    };
    const label = modelLabels(catalog);
    expect(label(name)).toBe("Orders · #31ab9001…dddddd");
    expect(label(other)).toBe("Managed model · #31ab9001…ddddda");
    expect(label("GPT", "GPT")).toBe("GPT");
    expect(label("GPT", "gpt-4.1")).toBe("GPT · gpt-4.1");
});

it("keeps expired, paused and exhausted models searchable with reasons", () => {
    const { studio } = connectHarness(createHarness());
    studio.managed.items = [
        { id, phase: "serving", progress: { lease_expires_at: 1 } },
    ];
    studio.endpoints = [
        session,
        endpoint("Paused", {}, { enabled: false }),
        endpoint("Busy", {}, { budget: budget({ can_dispatch: false }) }),
        endpoint("Limit", {}, { requests_remaining: 0 }),
    ];
    expect(modelChoices(studio).map((m) => m.reason)).toEqual([
        "Session ended",
        "Paused",
        "Budget unavailable",
        "Request limit reached",
    ]);
});
