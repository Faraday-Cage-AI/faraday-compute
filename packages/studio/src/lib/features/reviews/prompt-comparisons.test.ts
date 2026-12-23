import { expect, it } from "vitest";
import {
    candidate,
    endpointIssue,
    checkPrompts,
    promptsFromFile,
    promptLines,
} from "./prompt-comparisons.ts";
import { parseUpload } from "../data/upload.ts";
import { endpoint } from "../environments/comparisons/testing/fixtures.ts";

it("projects only prompts from a file, never reference answers or group IDs", () => {
    expect(
        promptsFromFile(
            'group,prompt,expected\nx,"Check a shipment, please.",canary\ny,Second question,secret',
            "source.csv",
        ).plain,
    ).toBe("Check a shipment, please.\nSecond question");
    expect(
        promptsFromFile(
            '{"question":"Move this order","name":"A"}',
            "service.jsonl",
        ).plain,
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
    expect(promptsFromFile(content, name).plain).toBe(
        "Next, please\nCan you help?",
    );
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

it("keeps context opt-in and assembles one complete prompt per source row", () => {
    const data = promptsFromFile(
        "prompt,context,approved answer,group,private_note\nOrder?,Pickup ready,canary,team1,secret\nOrder?,On hold,canary,team2,secret",
        "orders.csv",
    );
    expect(data).toEqual({
        plain: "Order?\nOrder?",
        withContext: "Order? Pickup ready\nOrder? On hold",
    });
    expect(checkPrompts(promptLines(data.plain))).toMatch(/duplicate/);
    const rows = promptLines(data.withContext!, "  Reply directly.  ");
    expect(rows).toEqual([
        "Order? Pickup ready Reply directly.",
        "Order? On hold Reply directly.",
    ]);
    expect(checkPrompts(rows)).toBe("");
    expect(promptLines("Request", "Write one.\r\n  No signature.")).toEqual([
        "Request Write one. No signature.",
    ]);
    expect(checkPrompts(promptLines("hello", "x".repeat(4000)))).toMatch(
        /row 1/,
    );
    expect(
        promptsFromFile(
            '{"input":"Question","Context":"Fact","answer":"No"}',
            "a.jsonl",
        ),
    ).toEqual({ plain: "Question", withContext: "Question Fact" });
    expect(
        promptsFromFile(
            "prompt,context_id,notes\nrequest,secret,private",
            "x.csv",
        ),
    ).toEqual({ plain: "request" });
});

it.each([
    "someone@example.org",
    "Bearer private_key",
    "",
    '"two\nlines"',
    "x".repeat(4000),
])("omits the entire context column when one record is unusable", (invalid) => {
    const loaded = promptsFromFile(
        "prompt,context\none,hidden\ntwo," + invalid,
        "test.csv",
    );
    expect(loaded.plain).toBe("one\ntwo");
    expect(loaded.withContext).toBeUndefined();
    expect(loaded.warning).toMatch(/Context omitted/);
    expect(JSON.stringify(loaded)).not.toMatch(
        /hidden|private_key|example.org/,
    );
});

it.each([
    ["orders.csv", "prompt,context\nFirst,Fact one\nSecond"],
    ["orders.csv", "prompt;context\nFirst;Fact one\nSecond"],
    ["orders.tsv", "prompt\tcontext\nFirst\tFact one\nSecond"],
])(
    "retains prompts when the trailing context field is omitted in %s",
    (name, content) => {
        const file = promptsFromFile(content, name);
        expect(file.plain).toBe("First\nSecond");
        expect(file.withContext).toBeUndefined();
        expect(file.warning).toMatch(/Context omitted. Check row 3/);
    },
);

it("never guesses a missing prompt or shifts other fields into context", () => {
    expect(() =>
        promptsFromFile("context\tprompt\nNo prompt", "q.tsv"),
    ).toThrow(/row 2/);
    expect(() =>
        promptsFromFile("prompt\tcode\tcontext\nMissing two fields", "q.tsv"),
    ).toThrow(/row 2/);
    expect(() =>
        promptsFromFile("prompt\tcontext\nToo\tmany\tfields", "q.tsv"),
    ).toThrow(/row 2/);
    expect(
        parseUpload("prompt\tcontext\nOnly prompt", "q.tsv").inputs[0].data,
    ).toBeNull();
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
    expect(endpointIssue(e, "synthetic")).toBe("Different data origin");
    expect(endpointIssue({ ...e, requests_remaining: 0 }, "customer")).toBe(
        "Request limit reached",
    );
    expect(endpointIssue({ ...e, digest: undefined }, "customer")).toMatch(
        /Missing endpoint/,
    );
    expect(
        endpointIssue(
            { ...e, budget: { ...e.budget!, enabled: false } },
            "customer",
        ),
    ).toBe("Budget paused");
    const spent = { ...e, funded_requests: 0 };
    expect(candidate(spent, "customer", false)).toBe(true);
    expect(
        candidate(
            { ...spent, credential_configured: false },
            "customer",
            false,
        ),
    ).toBe(false);
    e.config.trace!.consent!.fields = ["output"];
    expect(candidate(e, "customer")).toBe(false);
});

it("withholds a JSON number in the context column and accepts explicit text", () => {
    const read = (v: string) =>
        promptsFromFile(
            '{"prompt":"One","context":"Record one"}\n{"prompt":"Two","context":' +
                v +
                "}",
            "rows.jsonl",
        );
    const invalid = read("3");
    expect(invalid.warning).toMatch(/Context omitted. Check row 2/);
    expect(invalid.withContext).toBeUndefined();
    expect(invalid.plain).toBe("One\nTwo");
    expect(read('"3"').withContext).toBe("One Record one\nTwo 3");
});

it("never infers a question from a numeric JSON prompt", () => {
    expect(() => promptsFromFile('[{"prompt":12}]', "rows.json")).toThrow(
        /row 1/,
    );
    expect(promptsFromFile('[{"prompt":"12"}]', "rows.json").plain).toBe("12");
});
