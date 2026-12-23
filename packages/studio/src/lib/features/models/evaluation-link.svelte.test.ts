import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { sha256 } from "#lib/features/training/files.ts";
import {
    sagemakerCatalog,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import { trainedModel } from "./testing/fixtures.ts";
import EvaluationLink from "./evaluation-link.svelte";

afterEach(() => vi.unstubAllGlobals());
const id = "a".repeat(32);
const path = `/v1/managed-runs/${id}/recheck`;
const button = (name: string) => page.getByRole("button", { name });
const start = () => button("Start evaluation");

async function review(changes = {}, tenant = "synthetic", override?: string) {
    const h = connectHarness(createHarness(), { workspace_role: "admin" });
    const profile = "2".repeat(64);
    h.studio.managed.catalog = sagemakerCatalog({
        compute: { profile_sha256: profile },
        evaluation_only: { checkpoint: true, base: true },
    });
    const test = {
        test_sha256: "7".repeat(64),
        max_samples: 14,
        held_out: 10,
        min_score: 0.9,
        metric: "exact_match",
    };
    const model = {
        ...trainedModel(),
        phase: "failed",
        base_sha256: "1".repeat(64),
        source: { kind: "datasets", evidence_kind: "synthetic" },
        evaluation: null,
        first_evaluation: test,
    };
    const digest = "4".repeat(64);
    const fingerprint = await sha256(
        new Blob([JSON.stringify([tenant, "home", id, digest])]),
    );
    const fragment = override ?? `#review=checkpoint.${id}.420.${fingerprint}`;
    h.route = async (url, opts) => {
        if (url === "/v1/trained-models/" + id) return h.response(200, model);
        if (
            url ===
            path + "?target=checkpoint&serving_seconds=420&include_blocked=true"
        ) {
            return h.response(200, {
                ...test,
                first_evaluation: true,
                run_id: id,
                target: "checkpoint",
                artifact_sha256: model.artifact_sha256,
                base_sha256: model.base_sha256,
                checkpoint_sha256: model.model_sha256,
                profile_sha256: profile,
                cleanup_seconds: 1800,
                serving_requests: 0,
                serving_seconds: 420,
                max_serving_usd: "0.987500",
                quote_sha256: digest,
                ...changes,
            });
        }
        if (url === path && opts.method === "POST")
            return h.response(202, {
                id: "d".repeat(32),
                phase: "queued",
                serving_from: id,
                evaluation_only: "checkpoint",
                request: { serving_requests: 0 },
            });
        return h.normal(url);
    };
    await render(EvaluationLink, {
        props: { fragment },
        context: studioContext(h.studio),
    });
    expect(h.calls).toHaveLength(0);
    if (!override) await button("Review evaluation").click();
    return h;
}

it("requires a separate approval at the original price for the exact private test", async () => {
    const h = await review();
    await expect.element(page.getByText(/0.987500 maximum hold/)).toBeVisible();
    await expect.element(page.getByText(/Inference stays off/)).toBeVisible();
    await expect
        .element(page.getByText(/10 of 10 test cases/))
        .toHaveTextContent(/90%/);
    await expect.element(button("Review base check")).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
    await start().click();
    const [post] = writesOf(h.calls);
    expect(writesOf(h.calls)).toHaveLength(1);
    expect(post.path).toBe(path);
    expect(JSON.parse(String(post.options.body))).toEqual({
        id: expect.any(String),
        target: "checkpoint",
        serving_seconds: 420,
        max_serving_usd: "0.987500",
        quote_sha256: "4".repeat(64),
    });
    await expect.element(start()).not.toBeInTheDocument();
});

it("withdraws the start action after the operator becomes a viewer", async () => {
    const h = await review();
    await expect.element(start()).toBeVisible();
    h.studio.workspace!.workspace_role = "viewer";
    await expect.element(start()).not.toBeInTheDocument();
    await expect
        .element(page.getByText(/Ask a workspace operator/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([
    { quote_sha256: "8".repeat(64) },
    { serving_requests: 1 },
    { test_sha256: "1".repeat(64) },
    { max_samples: 13 },
    { metric: "contains" },
    { first_evaluation: false },
    { profile_sha256: "5".repeat(64) },
    { checkpoint_sha256: "e".repeat(64) },
])("rejects a stale or changed private quote %o", async (change) => {
    const h = await review(change);
    await expect.element(page.getByRole("alert")).toBeVisible();
    await expect.element(start()).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("refuses a different workspace and a malformed link", async () => {
    const h = await review({}, "another");
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(/new quote in MCP/);
    await button("Dismiss").click();
    const changed = await review({}, "synthetic", "#review=checkpoint.invalid");
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(/Invalid evaluation link/);
    expect(changed.calls).toHaveLength(0);
    expect(writesOf(h.calls)).toHaveLength(0);
});
