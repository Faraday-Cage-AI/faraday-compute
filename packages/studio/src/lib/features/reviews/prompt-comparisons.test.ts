import { expect, it } from "vitest";
import {
    candidate,
    checkPrompts,
    promptsFromFile,
} from "./prompt-comparisons.ts";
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
