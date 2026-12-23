import { expect, it } from "vitest";
import {
    candidate,
    checkPrompts,
    promptsFromFile,
} from "./prompt-comparisons.ts";
import { parseUpload } from "../data/upload.ts";
import { endpoint } from "../environments/comparisons/testing/fixtures.ts";

it("projects only prompts from a file, never reference answers or group IDs", () => {
    expect(
        promptsFromFile(
            'group,prompt,expected\nx,"Check a shipment, please.",canary\ny,Second question,secret',
            "source.csv",
        ),
    ).toBe("Check a shipment, please.\nSecond question");
    expect(
        promptsFromFile(
            '{"question":"Move this order","name":"A"}',
            "service.jsonl",
        ),
    ).toBe("Move this order");
    expect(() => promptsFromFile("answer,name\nhello,yes", "x.csv")).toThrow(
        /prompt/,
    );
    expect(() =>
        promptsFromFile('prompt,notes\n"one\ntwo",test', "x.csv"),
    ).toThrow(/row 2/);
    expect(() =>
        promptsFromFile("prompt,notes\ncontact@example.org,test", "x.csv"),
    ).toThrow(/row 2/);
    expect(checkPrompts(["Same text", "same    Text"])).toMatch(/duplicate/);
    expect(checkPrompts(["First", "Bearer tokenValueHere"])).toMatch(/row 2/);
    expect(checkPrompts(new Array(26).fill("q"))).toMatch(/25/);
});

it.each([
    ["prompts.csv", 'prompt\n"Next, please"\nCan you help?'],
    ["prompts.tsv", "question\nNext, please\nCan you help?"],
    ["prompts.json", '[{"input":"Next, please"},{"input":"Can you help?"}]'],
    ["prompts.jsonl", '{"prompt":"Next, please"}\n{"prompt":"Can you help?"}'],
    [
        "prompts.ndjson",
        '{"question":"Next, please"}\n{"question":"Can you help?"}',
    ],
    ["prompts.txt", "Next, please\r\nCan you help?\r\n"],
])("accepts an unlabeled prompt list from %s", (name, content) => {
    expect(promptsFromFile(content, name)).toBe("Next, please\nCan you help?");
});

it("accepts prompt-only files just for comparison and rejects invalid replacements", () => {
    expect(() => parseUpload("input\nRequest", "a.tsv")).toThrow(/2 to 100/);
    expect(() => promptsFromFile('prompt\n"Broken', "a.csv")).toThrow(/quotes/);
    expect(() => promptsFromFile("prompt\nA,B", "a.csv")).toThrow(/row 2/);
    expect(() => promptsFromFile("  \n ", "a.txt")).toThrow(/empty/);
    expect(() => promptsFromFile("corrupt \uFFFD file", "a.txt")).toThrow(
        /UTF-8/,
    );
    expect(() => promptsFromFile("test\n TEST ", "a.txt")).toThrow(/duplicate/);
    expect(() => promptsFromFile("call me@example.org", "a.txt")).toThrow(
        /row 1/,
    );
    expect(() => promptsFromFile("prompt\none\none", "a.csv")).toThrow(
        /duplicate/,
    );
});

it("only offers direct endpoints with funded evaluation capture matching the selected data type", () => {
    const e = endpoint(
        "writer",
        {
            trace: {
                evidence_kind: "customer",
                consent: {
                    fields: ["input", "output"],
                    retention_days: 1,
                    policy: {
                        approved_by: "Reviewer",
                        rights_ref: "approved",
                        allowed_uses: ["evaluation"],
                    },
                },
            },
        },
        {
            enabled: true,
            digest: "d".repeat(64),
            budget: {
                can_dispatch: true,
                digest: "a".repeat(64),
                available_usd: "1",
                config: { reserve_per_request_usd: "0.01" },
            },
        },
    );
    expect(candidate(e, "customer")).toBe(true);
    expect(candidate(e, "synthetic")).toBe(false);
    expect(candidate({ ...e, enabled: false }, "customer")).toBe(false);
    expect(candidate({ ...e, funded_requests: 0 }, "customer")).toBe(false);
    e.config.trace!.consent!.fields = ["output"];
    expect(candidate(e, "customer")).toBe(false);
});
