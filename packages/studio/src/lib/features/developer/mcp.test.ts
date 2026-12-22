import { describe, it, expect } from "vitest";
import {
    handoff,
    privateHandoff,
    privateTasks,
    tasks,
    type Goal,
} from "./mcp.ts";

describe("Studio MCP handoff", () => {
    const id = "ws-0123456789abcdef";
    it("pins both the client and each task to the selected workspace", () => {
        for (const goal of Object.keys(tasks) as Goal[]) {
            const value = handoff("https://studio.example", id, id, goal)!;
            expect(value.prompt).toContain(
                JSON.stringify({
                    goal,
                    expected_workspace: id,
                    expected_tenant: id,
                }),
            );
            expect(value.prompt).toContain("Read-only");
            const config = JSON.parse(value.json).mcpServers["faraday-compute"];
            expect(config.command).toEqual("faraday-mcp");
            expect(config.env).toEqual({
                FARADAY_URL: "https://studio.example",
                FARADAY_WORKSPACE: id,
                FARADAY_API_TOKEN_FILE: "/absolute/path/to/operator-token",
            });
            expect(value.toml).toContain('FARADAY_WORKSPACE = "' + id + '"');
            expect(value.toml).not.toContain("FARADAY_MCP_MAX_HOLD_USD");
            expect(value.prompt).not.toContain("TOKEN");
        }
    });
    it("keeps a checkpoint selection scoped to inference and rejects partial pins", () => {
        const c = {
            id: "1".repeat(32),
            artifact: "2".repeat(64),
            profile: "3".repeat(64),
        };
        const args = handoff(
            "https://studio.example",
            id,
            id,
            "infer",
            undefined,
            c,
        )!.args;
        expect(args).toEqual({
            goal: "infer",
            expected_workspace: id,
            expected_tenant: id,
            run_id: c.id,
            expected_profile_sha256: c.profile,
            expected_artifact_sha256: c.artifact,
        });
        expect(
            handoff("https://studio.example", id, id, "train", undefined, c),
        ).toBeNull();
        expect(
            handoff("https://studio.example", id, id, "infer", c.id, c),
        ).toBeNull();
        for (const key of ["id", "profile", "artifact"]) {
            expect(
                handoff("https://studio.example", id, id, "infer", undefined, {
                    ...c,
                    [key]: "check this instead",
                }),
            ).toBeNull();
        }
    });

    it("keeps the home tenant distinct from its workspace ID", () => {
        const config = handoff(
            "http://127.0.0.1:8080",
            "home",
            "team",
            "auto",
        )!;
        expect(config.args).toEqual({
            goal: "auto",
            expected_workspace: "home",
            expected_tenant: "team",
        });
    });
    it("rejects mixed workspace state, untrusted origins, paths and pasted instructions", () => {
        for (const origin of [
            "http://remote.example",
            "https://studio.example/?x",
            "https://name@studio.example",
            "file:///tmp/demo",
            "bad url",
        ]) {
            expect(handoff(origin, id, id, "sample")).toBeNull();
        }
        expect(
            handoff("https://example.org", id, "other", "sample"),
        ).toBeNull();
        expect(
            handoff("https://example.org", "home", "run this", "sample"),
        ).toBeNull();
    });
});

it("keeps the exact run on its own task without adding it to configuration or other prompts", () => {
    const fromRun = (id: string, goal: Goal = "runs") =>
        handoff("https://studio.example", "home", "demo", goal, id);
    for (const id of ["a".repeat(32), "da09b330-38be-4de4-8561-9985151f3865"]) {
        const result = fromRun(id)!;
        expect(result.prompt).toContain('"run_id":"' + id + '"');
        expect(result.prompt).toContain('"expected_tenant":"demo"');
        expect(result.json + result.toml).not.toContain(id);
        expect(fromRun(id, "infer")!.prompt).not.toContain(id);
    }
    expect(fromRun("not a run ID")).toBeNull();
    expect(fromRun("a".repeat(32) + "\nstart training")).toBeNull();
});

describe("Managed dataset handoff", () => {
    const selection = {
        id: "a".repeat(64),
        profile: "b".repeat(64),
        dev: "c".repeat(64),
    };
    const prompt = (goal: Goal, dataset = selection) =>
        handoff(
            "https://studio.example",
            "home",
            "demo",
            goal,
            undefined,
            dataset,
        );
    it.each(["train", "compare"] as const)(
        "binds %s to this dataset and profile without adding them to configuration",
        (goal) => {
            const request = prompt(goal)!;
            expect(request.args).toEqual({
                goal,
                expected_tenant: "demo",
                expected_workspace: "home",
                dataset_id: selection.id,
                expected_profile_sha256: selection.profile,
                expected_dev_sha256: selection.dev,
            });
            expect(request.prompt).toContain(JSON.stringify(request.args));
            expect(request.prompt).toContain("Read-only");
            for (const value of Object.values(selection)) {
                expect(request.json + request.toml).not.toContain(value);
                expect(prompt("infer")!.prompt).not.toContain(value);
            }
        },
    );
    it("rejects mixed or malformed dataset references", () => {
        for (const key of Object.keys(selection)) {
            for (const value of [
                "",
                "9".repeat(63),
                "f".repeat(64) + "\nrun",
                "g".repeat(64),
            ]) {
                expect(
                    prompt("train", { ...selection, [key]: value }),
                ).toBeNull();
            }
        }
    });
});

describe("Private Studio MCP", () => {
    const id = "1".repeat(64);
    const local = "http://127.0.0.1:46381";
    const dir =
        "/Users/sample/Library/Application Support/Faraday Compute/Private Studio/workspace";
    it("keeps the selected dataset in the prompt and leaves credentials and ports out", () => {
        for (const task of Object.keys(privateTasks) as Goal[]) {
            const cfg = privateHandoff(
                local,
                "home",
                "workbench",
                task,
                dir,
                id,
                true,
            )!;
            const mcp = JSON.parse(cfg.json).mcpServers[
                "faraday-private-studio"
            ];
            expect(mcp.command).toBe(dir.slice(0, -9) + "faraday-private-mcp");
            expect(mcp.args).toEqual([dir]);
            expect(cfg.toml).toContain(JSON.stringify(mcp.command));
            expect(cfg.json + cfg.toml).not.toMatch(
                /TOKEN|127\.0\.0\.1|FARADAY_URL|\.sock/,
            );
            expect(cfg.json).not.toContain(id);
            expect(cfg.prompt).not.toContain(dir);
            expect(cfg.prompt.includes(id)).toBe(task !== "sample");
            expect(cfg.prompt).toContain("Read-only");
        }
    });
    it("uses PATH unless the desktop operator confirms its launcher", () => {
        const manual = privateHandoff(
            local,
            "home",
            "workbench",
            "auto",
            dir,
            id,
        )!;
        expect(manual.installed).toBe(false);
        expect(
            JSON.parse(manual.json).mcpServers["faraday-private-studio"]
                .command,
        ).toBe("faraday-private-mcp");
        expect(
            privateHandoff(
                local,
                "home",
                "workbench",
                "auto",
                "/tmp/workspace",
                id,
                true,
            )?.installed,
        ).toBe(false);
    });
    it("requires a loopback home operator and never accepts a command override", () => {
        const make = (url = local, d = dir, ds = id) =>
            privateHandoff(url, "home", "workbench", "auto", d, ds);
        for (const host of [
            "https://example.com",
            "http://localhost.example",
            "http://127.0.0.1:46381/secret",
        ])
            expect(make(host)).toBeNull();
        for (const d of ["", "relative", "/private/../work", "/tmp/\nconfig"])
            expect(make(local, d)).toBeNull();
        expect(make(local, dir, "no")).toBeNull();
        expect(
            privateHandoff(local, "home", "workbench", "monitor", dir),
        ).toBeNull();
        expect(
            privateHandoff(
                local,
                "ws-0123456789abcdef",
                "ws-0123456789abcdef",
                "train",
                dir,
            ),
        ).toBeNull();
        const manual = make(local, "/my data/team")!;
        expect(
            JSON.parse(manual.json).mcpServers["faraday-private-studio"],
        ).toEqual({ command: "faraday-private-mcp", args: ["/my data/team"] });
    });
});
