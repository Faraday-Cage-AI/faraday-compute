import { describe, it, expect } from "vitest";
import { handoff, tasks, type Goal } from "./mcp.ts";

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
