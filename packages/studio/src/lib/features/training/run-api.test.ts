import { execFileSync } from "node:child_process";
import { expect, it } from "vitest";
import { runCommands } from "./run-api.ts";
import { managedRunRequest } from "./run-request.ts";
import type { LearningDraft } from "./types.ts";
import { savedDraft } from "./testing/draft-fixtures.ts";

const draft = savedDraft() as unknown as LearningDraft;
const id = "ed95a403-fe48-432d-a0e0-ecd77310c98f";
const profile = "b".repeat(64);
const version = "a".repeat(64);

it.each([null, draft])(
    "reviews and starts the same request with an explicit subcommand, draft %s",
    (saved) => {
        const sent = managedRunRequest(
            {
                max_training_usd: "2.50",
                max_serving_usd: "0.75",
                "recipe.lora_rank": 8,
            },
            id,
            saved,
        );
        // Check that neither shell expansions nor a delimiter in a field can escape the JSON.
        sent.feedback_ref =
            "it's $(echo executed)\nFARADAY_RUN_JSON\n$FARADAY_API_TOKEN";
        const space = saved ? "ws-aaaaaaaaaaaaaaaa" : "home";
        const base =
            "https://operator.invalid" +
            (saved ? "/w/" + space : "") +
            "/v1/managed-runs";
        const path = saved ? base + "/drafts/" + saved.id : base;
        const script = runCommands(space, saved, sent, profile, version);
        function run(action = "") {
            // A shell function captures the exact argument vector and file descriptors. No network.
            return execFileSync(
                "/bin/bash",
                [
                    "--noprofile",
                    "--norc",
                    "-c",
                    `
            curl() { echo "$@"; cat <&3; cat; }
            ${script}
            ${action ? "faraday_run " + action : ""}
        `,
                ],
                {
                    encoding: "utf-8",
                    env: {
                        PATH: "/usr/bin:/bin",
                        FARADAY_URL: "https://operator.invalid/",
                        FARADAY_API_TOKEN: "test-only",
                    },
                },
            );
        }
        expect(run()).toBe("");
        if (saved) expect(run("draft")).toContain("--url " + path + "\n");
        for (const action of ["check", "start"]) {
            const [args, auth, ...data] = run(action).split("\n");
            expect(args).toContain(
                "--url " +
                    path +
                    (action === "check"
                        ? "/prepare?include_blocked=true"
                        : "") +
                    " --data-binary @-",
            );
            expect(args).toContain("X-Faraday-Profile-SHA256: " + profile);
            expect(args).toContain("X-Faraday-Workflow-SHA256: " + version);
            expect(args).not.toContain("test-only");
            expect(auth).toBe("Authorization: Bearer test-only");
            expect(JSON.parse(data.join("\n"))).toEqual(
                JSON.parse(JSON.stringify(sent)),
            );
        }
        expect(run("status")).toContain("--url " + base + "/" + id + "\n");
        expect(run("stop")).toContain(
            "--url " + base + "/" + id + "/stop --request POST",
        );
    },
);

it("never interpolates invalid workspace, run or draft identifiers and pins", () => {
    const sent = managedRunRequest({}, id, draft);
    const bad = "$(echo unsafe)";
    expect(() => runCommands(bad, draft, sent, profile, version)).toThrow();
    expect(() =>
        runCommands("home", { ...draft, id: bad }, sent, profile, version),
    ).toThrow();
    expect(() =>
        runCommands("home", draft, { ...sent, id: bad }, profile, version),
    ).toThrow();
    expect(() => runCommands("home", draft, sent, bad, version)).toThrow();
    expect(() => runCommands("home", draft, sent, profile, bad)).toThrow();
});
