import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { sha256 } from "./files.ts";
import { checkedRetry } from "./capacity-retry.ts";
import { resolveReview } from "./mcp-review.ts";
import Review from "./mcp-review.svelte";
import {
    budgetReview,
    retryReview,
    managedRun,
    sagemakerCatalog,
} from "./testing/fixtures.ts";

afterEach(() => vi.unstubAllGlobals());
const id = "a5375875-e124-4465-8f40-556d22eaf756";
const source = { kind: "datasets", id: "e".repeat(64) };
const p = budgetReview(4, 6).workflow;
const profile = p.profile_sha256;
const encoded = (data: object) =>
    "#review=" +
    btoa(JSON.stringify(data))
        .replaceAll("+", "-")
        .replaceAll("/", "_")
        .replace(/=+$/, "");

async function review(
    changes: Record<string, unknown> = {},
    privateRetry = false,
) {
    const h = connectHarness(createHarness(), {
        workspace_role: "admin",
        artifacts: [{ ...source, name: "Release checks" }] as never,
    });
    h.studio.managed.catalog = sagemakerCatalog({
        compute: { profile_sha256: profile },
        models: [
            {
                name: "tiny",
                kind: "causal-lm",
                sha256: p.model_sha256,
                methods: ["sft"],
            },
        ],
    });
    const link = {
        id,
        model: p.model_sha256,
        version: privateRetry ? "e".repeat(64) : p.version_sha256,
        source: await sha256(
            new Blob([
                JSON.stringify(["synthetic", "home", profile, source.id]),
            ]),
        ),
        options: privateRetry
            ? { method: "sft", serving_requests: 0, retry_on_capacity: true }
            : {
                  method: "sft",
                  serving_requests: 4,
                  order_balance: true,
                  full_test_split: true,
              },
    };
    const request = {
        id,
        name: "studio-a5375875",
        model: "tiny",
        source,
        serving_requests: 4,
        evaluation: { max_samples: 96 },
        recipe: {
            method: "sft",
            lora_rank: 16,
            max_steps: 64,
            order_balance: "v1",
        },
    };
    const preview = {
        request,
        profile_sha256: profile,
        workflow: { ...p, raw_order_check: true, minimum: 1 },
        next_action: "approve_training_and_serving",
        raw_order_review: { min_score: 1 },
        ...(privateRetry
            ? {
                  workflow: retryReview(0, profile).capacity_retry.workflow,
                  raw_order_review: undefined,
                  data_origin: "synthetic",
                  request: {
                      ...request,
                      recipe: { ...request.recipe, order_balance: undefined },
                      serving_requests: 0,
                      capacity_retry_usd: "1.250000",
                  },
                  next_action: "approve_training",
              }
            : {}),
        reserved: false,
        ...changes,
    };
    h.route = async (url, options) => {
        if (url === "/v1/managed-runs/prepare?include_blocked=true")
            return h.response(200, preview);
        if (url === "/v1/managed-runs" && options.method === "POST")
            return h.response(201, {
                ...managedRun("queued"),
                id: id.replaceAll("-", ""),
            });
        return h.normal(url);
    };
    await render(Review, {
        props: { fragment: encoded(link) },
        context: studioContext(h.studio),
    });
    return { h, link, request };
}
const check = () => page.getByRole("button", { name: "Review run" });
const start = () => page.getByRole("button", { name: /Start run/ });

it.each([
    [10, "10 of 10 test cases"],
    [125, "96 of 125 test cases"],
    [undefined, "Up to 96 test cases"],
] as const)(
    "distinguishes the available test cases from the limit for %s",
    async (test, text) => {
        await review(test === undefined ? {} : { counts: { test } }, true);
        await check().click();
        await expect
            .element(page.getByText(text, { exact: false }))
            .toBeVisible();
    },
);

it("displays and preserves the private retry ceiling in an MCP handoff", async () => {
    const { h } = await review({}, true);
    await check().click();
    await expect.element(page.getByText(/Inference stays off/)).toBeVisible();
    await expect.element(start()).toHaveTextContent(/\$3\.62 maximum/);
    expect(h.calls).toHaveLength(1);
    expect(JSON.parse(String(h.calls[0].options.body))).toMatchObject({
        retry_on_capacity: true,
        serving_requests: 0,
    });
    await start().click();
    const post = h.calls.find(
        (c) => c.path === "/v1/managed-runs" && c.options.method === "POST",
    )!;
    expect(JSON.parse(String(post.options.body))).toMatchObject({
        capacity_retry_usd: "1.250000",
        serving_requests: 0,
    });
    expect(
        new Headers(post.options.headers).get("X-Faraday-Workflow-SHA256"),
    ).toBe("e".repeat(64));
});

it("preserves the complete raw order gate when showing one funded recovery", async () => {
    const data = retryReview(0, profile);
    const gate = { raw_order_check: true, minimum: 1 };
    const base = { ...data.workflow, ...gate };
    const workflow = { ...data.capacity_retry.workflow, ...gate };
    const offer = { ...data.capacity_retry, workflow };
    expect(checkedRetry(base, offer, 0)).toEqual(offer);
    expect(checkedRetry({ ...base, minimum: 0.9 }, offer, 0)).toBeUndefined();
    expect(checkedRetry({ ...base, minimum: null }, offer, 0)).toBeUndefined();
    const { h } = await review(
        { workflow, raw_order_review: { min_score: 1 } },
        true,
    );
    await check().click();
    await expect.element(page.getByText(/Requires 100%/)).toBeVisible();
    await expect.element(start()).toHaveTextContent(/\$3\.62 maximum/);
    expect(h.calls).toHaveLength(1);
});

it("rejects a retry price missing from the returned request", async () => {
    const { h } = await review(
        {
            request: {
                id,
                model: "tiny",
                source,
                recipe: { method: "sft" },
                serving_requests: 0,
            },
        },
        true,
    );
    await check().click();
    await expect.element(page.getByRole("alert")).toBeVisible();
    await expect.element(start()).not.toBeInTheDocument();
    expect(h.calls).toHaveLength(1);
});

it("checks the signed-in workspace first and submits only the reviewed expanded run on a separate click", async () => {
    const { h, request } = await review();
    expect(h.calls).toHaveLength(0);
    await check().click();
    await expect.element(start()).toBeVisible();
    await expect.element(page.getByText(/Requires 100%/)).toBeVisible();
    expect(h.calls).toHaveLength(1);
    expect(JSON.parse(String(h.calls[0].options.body))).toMatchObject({
        id,
        dataset: source.id,
        model: "tiny",
        order_balance: true,
        serving_requests: 4,
    });
    await start().click();
    const posts = h.calls.filter(
        (c) => c.path === "/v1/managed-runs" && c.options.method === "POST",
    );
    expect(posts).toHaveLength(1);
    expect(JSON.parse(String(posts[0].options.body))).toEqual(request);
    for (const call of [h.calls[0], posts[0]]) {
        const headers = new Headers(call.options.headers);
        expect(headers.get("X-Faraday-Profile-SHA256")).toBe(profile);
        expect(headers.get("X-Faraday-Workflow-SHA256")).toBe(p.version_sha256);
    }
});

it.each([
    { raw_order_review: { min_score: null }, next_action: "review_policy" },
    { reserved: true },
    { saved_model: { action: "saved" } },
    { raw_order_review: { min_score: 0.8 } },
    {
        workflow: {
            ...p,
            raw_order_check: true,
            minimum: 1,
            model_sha256: "7".repeat(64),
        },
    },
    { profile_sha256: "2".repeat(64) },
    { workflow: { ...p, version_sha256: "f".repeat(64) } },
    { launch_blocked: { reason: "active_runs" } },
])(
    "does not offer a start when the review changes or is blocked %j",
    async (changes) => {
        const { h } = await review(changes);
        await check().click();
        await expect.element(check()).toBeEnabled();
        await expect.element(start()).not.toBeInTheDocument();
        expect(h.calls).toHaveLength(1);
    },
);

it("prevents a viewer from refreshing or approving the quote", async () => {
    const { h } = await review();
    h.studio.workspace = { ...h.studio.workspace!, workspace_role: "viewer" };
    await expect.element(check()).toBeDisabled();
    expect(h.calls).toHaveLength(0);
});

it("rejects cross-workspace, changed profile, injected fields and ambiguous model links without a request", async () => {
    const { h, link } = await review();
    for (const change of [
        { source: "f".repeat(64) },
        { model: "7".repeat(64) },
        { id: "no" },
        { options: { ...link.options, dataset: source.id } },
        { options: { ...link.options, serving_requests: -1 } },
        { url: "https://example.org" },
    ]) {
        expect(
            await resolveReview(h.studio, encoded({ ...link, ...change })),
        ).toBeUndefined();
    }
    const catalog = h.studio.managed.catalog!;
    catalog.models.push(catalog.models[0]);
    expect(await resolveReview(h.studio, encoded(link))).toBeUndefined();
    catalog.models.pop();
    catalog.compute!.profile_sha256 = "7".repeat(64);
    expect(await resolveReview(h.studio, encoded(link))).toBeUndefined();
    catalog.compute!.profile_sha256 = profile;
    h.studio.workspace!.tenant = "other";
    expect(await resolveReview(h.studio, encoded(link))).toBeUndefined();
    expect(h.calls).toHaveLength(0);
});
