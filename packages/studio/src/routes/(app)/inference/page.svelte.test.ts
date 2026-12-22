import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { providerCatalog } from "#lib/features/developer/testing/fixtures.ts";
import { inferenceClientExamples } from "#lib/codegen/inference-client.js";
import { startModelComparison } from "#lib/features/environments/comparisons/actions.ts";
import {
    openInferenceQuickstart,
    openInferenceRequest,
} from "#lib/features/inference/open.ts";
import { playgroundDetailViews } from "#lib/features/inference/playground/detail-views.ts";
import {
    alias,
    aliasesOf,
    chatCalls,
    chunk,
    endpoint,
    requestRecord,
    useInferenceData,
    type InferenceData,
} from "#lib/features/inference/playground/testing/fixtures.ts";
import DetailHost from "#lib/shell/detail-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import "../../layout.css";
import Page from "./+page.svelte";

vi.mock("#lib/features/environments/comparisons/actions.ts", () => ({
    startModelComparison: vi.fn(),
    compareEnvironment: vi.fn(() => true),
    showEnvironmentPreview: vi.fn(),
}));

beforeEach(async () => {
    await page.viewport(1280, 900);
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.mocked(startModelComparison).mockClear();
});

type Answer = Response | Promise<Response> | undefined;

interface Options {
    data?: InferenceData;
    route?: (path: string, options: RequestInit) => Answer;
    view?: "models" | "playground";
}

async function show({ data = {}, route, view = "models" }: Options = {}) {
    const h = connectHarness(createHarness());
    h.studio.page = "inference";
    h.studio.inference.view = view;
    useInferenceData(h, data, route);
    const context = studioContext(h.studio);
    render(Page, { context });
    render(DetailHost, { props: { views: playgroundDetailViews }, context });
    await expect
        .element(page.getByRole("tab", { name: "Models" }))
        .toBeVisible();
    return h;
}

const dialog = () => page.getByRole("dialog");
const card = (name: string) => page.getByRole("article", { name, exact: true });
const writes = (h: ReturnType<typeof createHarness>) =>
    h.calls.filter((c) => c.options.method && c.options.method !== "GET");

const orders = () => endpoint("orders-v1", { model: "base-model" });

it("opens the actual answering session for split traffic without quoting the baseline", async () => {
    const baseId = "a".repeat(32),
        candidateId = "b".repeat(32);
    const baseline = endpoint("managed-" + baseId);
    const candidate = endpoint("managed-" + candidateId);
    const model = alias("orders", baseline, {
        rollout: {
            percent: 10,
            baseline: { endpoint: baseline.config.name },
            candidate: { endpoint: candidate.config.name },
        } as import("#lib/features/inference/access/releases.ts").Stage,
    });
    const h = await show({
        view: "playground",
        data: {
            endpoints: [baseline, candidate],
            aliases: aliasesOf([model]),
        },
    });
    h.studio.managed.items = [baseId, candidateId].map((id) => ({
        id,
        progress: { endpoint: { model: "managed-" + id } },
        compute_estimates: {
            serving: { hourly_usd: id === baseId ? "6.5" : "1.75" },
        },
    }));
    h.studio.inference.model = model.name;
    h.studio.inference.messages = [
        {
            role: "assistant",
            content: "Hold order",
            record: requestRecord("reply", {
                model: model.name,
                endpoint: candidate.config.name,
                estimated_token_cost_usd: null,
            }),
        },
    ];
    await expect.element(page.getByText(/Split traffic/)).toBeVisible();
    await expect.element(page.getByText("$6.5/h")).not.toBeInTheDocument();
    await page
        .getByRole("button", { name: "Session costs", exact: true })
        .click();
    expect(h.studio.detail?.params).toMatchObject({
        id: candidateId,
        section: "charges",
    });
});

it("lists model names and endpoints with unset prices, escaped names and status", async () => {
    const target = orders();
    const h = await show({
        data: {
            endpoints: [target, endpoint("paused-v1", {}, { enabled: false })],
            aliases: {
                ...aliasesOf([alias('<img onerror="bad">', target)]),
                errors: [{ name: "broken" }],
            },
        },
    });

    await expect
        .element(card('<img onerror="bad">').getByText("Model name · v2"))
        .toBeVisible();
    expect(document.querySelector("article img")).toBeNull();
    await expect
        .element(card("orders-v1").getByText("Configured"))
        .toBeVisible();
    await expect.element(card("paused-v1")).not.toBeInTheDocument();
    await page.getByRole("button", { name: "Show paused (1)" }).click();
    await expect
        .element(card("paused-v1").getByText("Paused", { exact: true }))
        .toBeVisible();
    expect(card("orders-v1").getByText("Not set").elements()).toHaveLength(2);
    await expect.element(card("orders-v1").getByText("$0.10")).toBeVisible();
    await expect
        .element(card("orders-v1").getByText("10 requests left"))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Some model names could not be verified. Open Manage → Model names to review them.",
            ),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Operator-set token estimates. Holds are not charges. Availability is checked when you send.",
            ),
        )
        .toBeVisible();

    const search = page.getByRole("searchbox", { name: "Search models" });
    await expect.element(search).toHaveAttribute("maxlength", "120");
    await search.fill("NO MATCH");
    await expect
        .element(page.getByRole("heading", { name: "No matching models" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Clear search" }).click();
    await expect.element(search).toHaveValue("");
    await expect.element(search).toHaveFocus();
    await expect.element(card("orders-v1")).toBeVisible();

    await card("orders-v1").getByRole("button", { name: "Benchmark" }).click();
    expect(startModelComparison).toHaveBeenCalledWith(h.studio, "orders-v1");
    expect(writes(h)).toEqual([]);
});

it("offers setup and training when no model is connected", async () => {
    const h = await show();
    await expect
        .element(
            page.getByRole("heading", { name: "Connect your first model" }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("link", { name: "View training" }))
        .toHaveAttribute("href", "/studio/training");
    expect(
        page
            .getByText("Operator-set token estimates.", { exact: false })
            .query(),
    ).toBeNull();

    await page
        .getByRole("group", { name: "Inference actions" })
        .getByRole("button", { name: "Manage" })
        .click();
    await page.getByRole("menuitem", { name: "Budgets" }).click();
    expect(h.studio.detail?.view).toBe("inference-budgets");
    h.studio.closeDetail();
    await expect.element(dialog()).not.toBeInTheDocument();
    h.studio.inference.setupDraft = { name: "earlier" };
    await page
        .getByRole("group", { name: "Inference actions" })
        .getByRole("button", { name: "Add endpoint" })
        .click();
    expect(h.studio.detail?.view).toBe("inference-setup");
    expect(h.studio.inference.setupDraft).toBeNull();
});

it("tries a model name in the playground and opens its API example without a model request", async () => {
    const target = orders();
    const h = await show({
        data: {
            endpoints: [target],
            aliases: aliasesOf([alias("orders", target)]),
        },
    });
    await card("orders").getByRole("button", { name: "Try model" }).click();
    await expect
        .element(page.getByRole("tab", { name: "Playground" }))
        .toHaveAttribute("aria-selected", "true");
    await expect
        .element(page.getByRole("combobox", { name: "Model" }))
        .toHaveValue("orders");
    await expect
        .element(page.getByText("→ orders-v1 · Version 2"))
        .toBeVisible();
    expect(h.studio.inference.stream).toBe(false);
    await expect
        .element(page.getByRole("checkbox", { name: "Stream reply" }))
        .not.toBeChecked();

    await page.getByRole("tab", { name: "Models" }).click();
    await card("orders").getByRole("button", { name: "Use API" }).click();
    await expect.element(dialog().getByText(/model = "orders"/)).toBeVisible();
    expect(h.studio.detail?.title).toBe("Use orders");
    await dialog().getByRole("button", { name: "Operator CLI" }).click();
    await expect
        .element(dialog().getByText(/inference ask orders --input-file/))
        .toBeVisible();
    expect(chatCalls(h)).toEqual([]);
    expect(writes(h)).toEqual([]);
});

it("test_quickstart_switches_copies_and_downloads_without_a_model_request", async () => {
    const target = orders();
    const h = await show({
        data: {
            endpoints: [target],
            aliases: aliasesOf([alias("orders", target)]),
        },
    });
    const writeText = vi
        .spyOn(navigator.clipboard, "writeText")
        .mockResolvedValue(undefined);
    h.studio.inference.model = "orders";
    openInferenceQuickstart(h.studio);
    await dialog().getByRole("button", { name: "cURL" }).click();
    await dialog().getByRole("button", { name: "2. Request JSON" }).click();
    await dialog().getByRole("button", { name: "Copy example" }).click();
    await vi.waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(JSON.parse(writeText.mock.calls[0][0]).model).toBe("orders");
    await dialog()
        .getByRole("button", { name: "Download request.json" })
        .click();
    const json = h.downloads.at(-1);
    expect(json?.filename).toBe("request.json");
    expect(JSON.parse(await json!.blob.text()).model).toBe("orders");

    // This page is served over loopback, where company access headers are refused.
    await dialog().getByRole("button", { name: "Company access" }).click();
    await dialog().getByRole("button", { name: "Access headers: off" }).click();
    expect(h.studio.notice.message).toBe(
        "Company access headers require HTTPS.",
    );
    await expect
        .element(dialog().getByRole("button", { name: "Access headers: off" }))
        .toHaveAttribute("aria-pressed", "false");

    await dialog().getByRole("button", { name: "Python" }).click();
    await dialog()
        .getByRole("button", { name: "Download Python file" })
        .click();
    const python = h.downloads.at(-1);
    expect(python?.filename).toBe("faraday_inference.py");
    expect(await python!.blob.text()).toMatch(/model = "orders"/);
    expect(writes(h)).toEqual([]);
    expect(h.calls).toEqual([]);

    const secure = inferenceClientExamples(
        "https://studio.example",
        "orders",
        true,
    );
    expect(secure.python).toMatch(/CF_ACCESS_CLIENT_SECRET/);
    expect(() =>
        inferenceClientExamples("https://studio.example", "bad;name"),
    ).toThrow(/registered model/);
});

it("asks for a model before showing an API example", async () => {
    const h = await show();
    openInferenceQuickstart(h.studio);
    await expect
        .element(
            dialog().getByText(
                "Add an endpoint or train a model, then open its API example.",
            ),
        )
        .toBeVisible();
    expect(h.studio.detail?.title).toBe("Choose a model");
});

it("explains why nothing can be sent yet and shows a sample without calling a model", async () => {
    const h = await show({ view: "playground" });
    await expect
        .element(page.getByRole("heading", { name: "Connect a model" }))
        .toBeVisible();
    await expect
        .element(page.getByText("Add an endpoint to send your first request."))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Send" }))
        .toBeDisabled();
    await expect
        .element(page.getByRole("textbox", { name: "Message" }))
        .toBeDisabled();
    await expect
        .element(page.getByRole("heading", { name: "Start with a model" }))
        .toBeVisible();

    await page.getByRole("button", { name: "See a sample" }).click();
    await expect.element(page.getByText("Simulated")).toBeVisible();
    await expect
        .element(page.getByText("Fixed text preview. No model was called."))
        .toBeVisible();
    expect(page.getByRole("textbox", { name: "Message" }).query()).toBeNull();
    await page.getByRole("button", { name: "Use an endpoint" }).click();
    await expect
        .element(page.getByRole("heading", { name: "Connect a model" }))
        .toBeVisible();
    expect(chatCalls(h)).toEqual([]);
});

it("shows the reason a chosen endpoint cannot take a request", async () => {
    const cases: [ReturnType<typeof endpoint>, string][] = [
        [
            endpoint("off", {}, { enabled: false }),
            "This endpoint is disabled. Ask the operator to enable it.",
        ],
        [
            endpoint("nobudget", {}, { budget: null }),
            "Set up a budget before sending a request.",
        ],
        [
            endpoint(
                "nokey",
                { api_key_env: "MODEL_KEY" },
                { credential_configured: false },
            ),
            "Set MODEL_KEY on the operator host and restart the server.",
        ],
        [
            endpoint("used", {}, { requests_remaining: 0 }),
            "Request allowance reached. Review usage with the operator.",
        ],
    ];
    const h = await show({
        data: { endpoints: cases.map(([e]) => e) },
        view: "playground",
    });
    for (const [e, reason] of cases) {
        h.studio.inference.model = e.config.name;
        await expect.element(page.getByText(reason)).toBeVisible();
        await expect
            .element(page.getByRole("button", { name: "Send" }))
            .toBeDisabled();
    }
});

it("checks the AWS connection without a prompt and downloads the access plan", async () => {
    const aws = endpoint("bedrock-v1", {
        provider: "bedrock",
        aws: {
            service: "bedrock",
            account_id: "123456789012",
            region: "us-east-1",
        },
    });
    const plan = { policies: [{ name: "invoke" }] };
    const h = await show({
        data: { endpoints: [aws] },
        view: "playground",
        route: (path) =>
            path === "/v1/inference/endpoints/bedrock-v1/readiness"
                ? h.response(200, {
                      state: "reachable",
                      ready_for_smoke_test: true,
                      checked_at: "2026-12-10T01:00:00Z",
                      identity: { status: "passed", message: "<b>role</b>" },
                      model_access: { status: "passed" },
                      route: { status: "not_required" },
                  })
                : path === "/v1/inference/endpoints/bedrock-v1/access-plan"
                  ? h.response(200, plan)
                  : undefined,
    });
    await expect
        .element(
            page.getByText(
                "Check the AWS connection and resolve any blocked checks before sending.",
            ),
        )
        .toBeVisible();
    await page
        .getByRole("button", { name: "Connection, budget & limits" })
        .click();
    const section = page.getByRole("region", { name: "AWS connection" });
    await expect.element(section.getByText("Not checked")).toBeVisible();
    await section.getByRole("button", { name: "Check AWS connection" }).click();
    await expect.element(section.getByText("Runtime reachable")).toBeVisible();
    await expect
        .element(section.getByText("<b>role</b>", { exact: true }))
        .toBeVisible();
    await expect
        .element(section.getByText("not required", { exact: true }))
        .toBeVisible();
    expect(writes(h).map((c) => c.path)).toEqual([
        "/v1/inference/endpoints/bedrock-v1/readiness",
    ]);
    await page.getByRole("textbox", { name: "Message" }).fill("Hello");
    await expect
        .element(page.getByRole("button", { name: "Send" }))
        .toBeEnabled();

    await section.getByRole("button", { name: "Access plan" }).click();
    await dialog()
        .getByRole("button", { name: "Download access plan" })
        .click();
    const saved = h.downloads.at(-1);
    expect(saved?.filename).toBe("aws-access-plan.json");
    expect(JSON.parse(await saved!.blob.text())).toEqual(plan);
    expect(chatCalls(h)).toEqual([]);
});

it("streams a reply, stops it and requires a review before a new paid attempt", async () => {
    const target = orders();
    let requestStatus = "pending";
    let requestId = "";
    const h = await show({
        data: { endpoints: [target] },
        view: "playground",
        route: (path, options) => {
            if (path === "/v1/chat/completions") {
                requestId = (options.headers as Record<string, string>)[
                    "Idempotency-Key"
                ];
                const body = new ReadableStream({
                    start(c) {
                        options.signal?.addEventListener("abort", () =>
                            c.error(new Error("aborted")),
                        );
                        c.enqueue(
                            new TextEncoder().encode(
                                `data: ${JSON.stringify(chunk(requestId, { content: "<i>partial</i> text" }, null, {}, "orders-v1"))}\n\n`,
                            ),
                        );
                    },
                });
                return new Response(body, {
                    headers: {
                        "Content-Type": "text/event-stream",
                        "X-Faraday-Request-ID": requestId,
                    },
                });
            }
            if (path.startsWith("/v1/inference/requests/"))
                return h.response(200, {
                    id: requestId,
                    status: requestStatus,
                });
            return undefined;
        },
    });
    await expect
        .element(page.getByRole("combobox", { name: "Model" }))
        .toHaveValue("orders-v1");
    await expect
        .element(page.getByRole("checkbox", { name: "Stream reply" }))
        .toBeChecked();
    const message = page.getByRole("textbox", { name: "Message" });
    await message.fill("Approved synthetic prompt");
    await message.click();
    await userEvent.keyboard("{Control>}{Enter}{/Control}");

    await expect.element(page.getByText("Receiving reply…")).toBeVisible();
    await expect.element(page.getByText("<i>partial</i> text")).toBeVisible();
    expect(document.querySelector("[aria-live] i")).toBeNull();
    await expect.element(page.getByText("No automatic retries")).toBeVisible();
    expect(h.studio.inference.pending).toBe(true);
    await page.getByRole("button", { name: "Stop stream" }).click();

    await expect.element(page.getByText("Partial reply")).toBeVisible();
    await expect
        .element(
            page.getByText(/^Stream stopped\. The provider may still finish/),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Check the interrupted request before starting a new attempt.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Send" }))
        .toBeDisabled();

    await page.getByRole("button", { name: "Check request" }).click();
    await expect
        .element(dialog().getByRole("button", { name: "Check again" }))
        .toBeVisible();
    expect(
        dialog().getByRole("button", { name: "Allow a new request" }).query(),
    ).toBeNull();
    requestStatus = "interrupted";
    await dialog().getByRole("button", { name: "Check again" }).click();
    await dialog().getByRole("button", { name: "Allow a new request" }).click();
    await expect.element(dialog()).not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Send new request" }))
        .toBeEnabled();
    expect(chatCalls(h)).toHaveLength(1);
    expect(h.studio.inference.draft).toBe("Approved synthetic prompt");
});

it("sends a personal key with one direct request and clears it", async () => {
    const direct = endpoint(
        "direct",
        { provider: "openai", base_url: "https://api.openai.com/v1" },
        { credential_configured: false },
    );
    const h = await show({
        data: { endpoints: [direct] },
        view: "playground",
        route: (path, options) =>
            path === "/v1/chat/completions"
                ? h.response(200, {
                      choices: [
                          {
                              message: {
                                  role: "assistant",
                                  content: "Direct answer",
                              },
                          },
                      ],
                      faraday: {
                          id: (options.headers as Record<string, string>)[
                              "Idempotency-Key"
                          ],
                          status: "completed",
                          elapsed_ms: 1500,
                          usage: null,
                      },
                  })
                : undefined,
    });
    expect(
        page.getByRole("checkbox", { name: "Stream reply" }).query(),
    ).toBeNull();
    const key = page.getByLabelText("API key");
    await expect.element(page.getByText("OpenAI key required")).toBeVisible();
    await key.fill("sk-one-request");
    await page.getByRole("textbox", { name: "Message" }).fill("Hello");
    await page.getByRole("button", { name: "Send" }).click();
    await expect.element(page.getByText("Direct answer")).toBeVisible();
    await expect.element(page.getByText("1.50 s total")).toBeVisible();
    await expect.element(page.getByText("Usage unknown")).toBeVisible();
    const sent = chatCalls(h);
    expect(sent).toHaveLength(1);
    expect(sent[0].options.headers["X-Faraday-Provider-Key"]).toBe(
        "sk-one-request",
    );
    await expect.element(page.getByLabelText("API key")).toHaveValue("");
    expect(JSON.stringify(h.studio.inference)).not.toContain("sk-one-request");
});

it("lists the latest ten matching requests and opens their metadata", async () => {
    const target = orders();
    const records = [
        ...Array.from({ length: 12 }, (_, i) =>
            requestRecord(`req-${String(i).padStart(2, "0")}-abcdef`, {
                ...(i === 0
                    ? {
                          usage: null,
                          estimated_token_cost_usd: null,
                          elapsed_ms: null,
                      }
                    : {}),
            }),
        ),
        requestRecord("other-request", { endpoint: "other" }),
    ];
    const h = await show({
        data: { endpoints: [target], requests: records },
        view: "playground",
        route: (path) =>
            path.startsWith("/v1/inference/requests/")
                ? h.response(200, records[0])
                : undefined,
    });
    const table = page.getByRole("table");
    await expect.element(table).toBeVisible();
    expect(table.getByRole("row").elements()).toHaveLength(11);
    expect(table.getByText("Unknown").elements()).toHaveLength(3);
    expect(page.getByText("other-requ").query()).toBeNull();
    await table.getByRole("button", { name: "req-00-abc" }).click();
    await expect.element(dialog().getByText("Time unknown")).toBeVisible();
    await expect
        .element(dialog().getByRole("button", { name: "Request metadata" }))
        .toBeVisible();
    expect(h.studio.detail?.title).toBe("Request req-00-abc");
    expect(
        dialog().getByRole("button", { name: "Check again" }).query(),
    ).toBeNull();
});

it("says when the instance has no record of an interrupted attempt and offers a way back to a comparison", async () => {
    const h = await show({
        route: (path) =>
            path.startsWith("/v1/inference/requests/")
                ? h.response(404, { detail: "Not found" })
                : undefined,
    });
    h.studio.inference.interrupted = {
        requestId: "lost-request",
        prompt: "p",
        content: "",
        reviewed: false,
    };
    openInferenceRequest(h.studio, "lost-request", "run-a");
    await expect
        .element(
            dialog().getByText(/^No record is available for lost-request\./),
        )
        .toBeVisible();
    expect(h.studio.detail?.title).toBe("Request not recorded");
    await expect
        .element(dialog().getByRole("button", { name: "Back to comparison" }))
        .toBeVisible();
    await dialog().getByRole("button", { name: "Allow a new request" }).click();
    expect(
        (h.studio.inference.interrupted as { reviewed: boolean }).reviewed,
    ).toBe(true);
    expect(h.studio.detail).toBeNull();
});
it("opens a private server draft for an unlisted ID without saving or sending a prompt", async () => {
    const h = await show({
        route: (path, options) => {
            if (path === "/v1/providers")
                return Response.json(providerCatalog());
            if (path === "/v1/inference/budgets") return Response.json([]);
            if (path === "/v1/inference/open-models/search") {
                const { query } = JSON.parse(String(options.body));
                const repo = query || "thinkingmachines/Inkling";
                return Response.json({
                    items: [
                        {
                            repository: repo,
                            source: query ? "unlisted" : "preset",
                            endpoints: [],
                            training: [],
                            routes: [{ provider: "custom", model: repo }],
                        },
                    ],
                    next_offset: null,
                    training_available: false,
                });
            }
        },
    });
    await page.getByRole("tab", { name: "Browse" }).click();
    await expect.element(card("thinkingmachines/Inkling")).toBeVisible();
    await page
        .getByRole("searchbox", { name: "Find open models" })
        .fill("example-lab/Acme-7B");
    const item = card("example-lab/Acme-7B");
    await expect.element(item.getByText(/Unverified ID/)).toBeVisible();
    await item.getByRole("button", { name: "Connect server" }).click();
    await expect
        .poll(() => h.studio.form?.state?.values.model)
        .toBe("example-lab/Acme-7B");
    expect(h.studio.form?.state?.values).toMatchObject({
        provider: "custom",
        name: "acme-7b-private",
        api_key_env: "PRIVATE_MODEL_API_KEY",
    });
    expect(
        writes(h).every((c) => c.path === "/v1/inference/open-models/search"),
    ).toBe(true);
});

it("shows reviewed quality separately from delivery and previews only eligible examples", async () => {
    const trace = "f33852e6-5202-48f0-926d-a9d7cf291346";
    const h = await show({
        data: { endpoints: [orders()] },
        route: (path, options) => {
            if (path.startsWith("/v1/inference/endpoints/orders-v1/monitor?")) {
                const target_ms = Number(
                    new URL(path, "https://example.org").searchParams.get(
                        "target_ms",
                    ),
                );
                return Response.json({
                    endpoint: "orders-v1",
                    endpoint_digest: "a".repeat(64),
                    requests: 25,
                    completed: 22,
                    failed: 2,
                    pending: 0,
                    unknown: 1,
                    grouped: 12,
                    batch_groups: 3,
                    p50_ms: 30,
                    p95_ms: 102,
                    target_ms,
                    above_target: target_ms < 102 ? 2 : 0,
                    priced: 14,
                    estimated_token_usd: 0.0009,
                    token_usd_per_1000_correct: null,
                    reviewed: 9,
                    correct: 8,
                    reported_failures: 1,
                    trace_coverage: 13,
                    adaptive_supported: true,
                    flagged: 1,
                    attention: [
                        {
                            request_id: trace,
                            trace_id: trace,
                            reasons: ["correction"],
                            elapsed_ms: 112,
                        },
                    ],
                    approved_trace_ids: {
                        exact_match: [trace],
                        json_match: ["abafced4-293f-424b-91d1-2274dc03a91c"],
                    },
                });
            }
            if (path === "/v1/traces/environment-plan")
                return Response.json({
                    digest: "d".repeat(64),
                    selection: JSON.parse(String(options.body)),
                    ready: false,
                });
        },
    });
    await page.getByRole("tab", { name: "Monitor" }).click();
    await expect.element(page.getByText("22 / 25")).toBeVisible();
    await expect.element(page.getByText("8 / 9")).toBeVisible();
    await expect.element(page.getByText("Expert correction")).toBeVisible();
    await page.viewport(390, 844);
    try {
        const endpointBox = page
            .getByRole("combobox", { name: "Endpoint", exact: true })
            .element()
            .getBoundingClientRect();
        const recentBox = page
            .getByRole("combobox", { name: "Recent requests" })
            .element()
            .getBoundingClientRect();
        expect(endpointBox.width).toBeGreaterThan(240);
        expect(endpointBox.bottom).toBeLessThanOrEqual(recentBox.top);
    } finally {
        await page.viewport(1280, 900);
    }
    await page.getByText("Adaptive batching headers").click();
    await expect
        .element(page.getByText(/X-Faraday-Batch-Window-Ms: auto/))
        .toBeVisible();
    await page
        .getByRole("combobox", { name: "Latency target" })
        .selectOptions("100");
    await expect.element(page.getByText(/2 over target/)).toBeVisible();
    expect(writes(h)).toHaveLength(0);
    await page
        .getByRole("button", { name: /Preview training and evals .*exact/ })
        .click();
    await vi.waitFor(() =>
        expect(h.studio.traceEnvironmentPreview?.plan.selection).toEqual({
            name: "orders-v1-review",
            trace_ids: [trace],
        }),
    );
    expect(writes(h)).toHaveLength(1);
    expect(h.studio.traceEnvironmentPreview?.started).toBe(false);
});

it("discards a monitor response with a different endpoint digest", async () => {
    const h = await show({
        data: { endpoints: [orders()] },
        route: (path) =>
            path.includes("/monitor?")
                ? Response.json({
                      endpoint: "orders-v1",
                      endpoint_digest: "f".repeat(64),
                      requests: 0,
                      target_ms: 1000,
                  })
                : undefined,
    });
    await page.getByRole("tab", { name: "Monitor" }).click();
    await expect.element(page.getByRole("alert")).toBeVisible();
    expect(writes(h)).toHaveLength(0);
});

it("shows recurring corrections and checks only the schema after operator review", async () => {
    const trace = "f33852e6-5202-48f0-926d-a9d7cf291346";
    const approval_digest = "c".repeat(64);
    const prefix = "/v1/inference/endpoints/orders-v1/monitor";
    const counts = {
        requests: 3,
        checked: 3,
        flagged: 1,
        caught: 1,
        missed: 1,
        false_alarms: 0,
        correct_passes: 1,
    };
    let settings: unknown = {
        revision: 0,
        rule: { mode: "off", fields: {}, labels: [] },
    };
    const report = () => ({
        endpoint: "orders-v1",
        endpoint_digest: "a".repeat(64),
        scope: "available",
        settings,
        results: {
            current: counts,
            previous: { ...counts, checked: 0 },
            reasons: [{ issue: "missing_field", field: "units", count: 1 }],
            flags: [
                {
                    request_id: trace,
                    trace_id: trace,
                    issue: "missing_field",
                    field: "units",
                    grade: "incorrect",
                    reviewable: false,
                },
            ],
        },
    });
    const h = await show({
        data: { endpoints: [orders()] },
        route: (path, options) => {
            if (path.startsWith(prefix + "?"))
                return Response.json({
                    endpoint: "orders-v1",
                    endpoint_digest: "a".repeat(64),
                    requests: 3,
                    target_ms: 1000,
                    completed: 3,
                    pending: 0,
                    failed: 0,
                    unknown: 0,
                    reviewed: 3,
                    correct: 1,
                    flagged: 2,
                    attention: [],
                    approved_trace_ids: {},
                    p50_ms: 8,
                    p95_ms: 11,
                    token_usd_per_1000_correct: null,
                    estimated_token_usd: 0,
                    priced: 0,
                    reported_failures: 0,
                    grouped: 0,
                    batch_groups: 0,
                    trace_coverage: 3,
                    above_target: 0,
                    duplicate_reviews: 0,
                    corrections: [
                        { reason: "wrong_number", trace_id: trace, count: 2 },
                    ],
                    answer_checks: report(),
                    practice_tasks: { repair: 2 },
                });
            if (path.startsWith(prefix + "/preview?")) {
                return Response.json({
                    model_requests: 0,
                    approval_digest,
                    report: {
                        ...report(),
                        settings: {
                            revision: 0,
                            rule: JSON.parse(String(options.body)).rule,
                        },
                    },
                });
            }
            if (path === "/v1/data/record-practice") {
                return Response.json({
                    recipe: JSON.parse(String(options.body)),
                    version: "record-practice-v1",
                    count: 60,
                    evidence_kind: "synthetic",
                    model_requests: 0,
                    metric: "json_match",
                    edge_cases: 30,
                    rows: Array.from({ length: 60 }, (_, i) => ({
                        row: i + 1,
                        group: i.toString(16).padStart(64, "0"),
                        prompt: "Units in repair order " + i,
                        answer: JSON.stringify({ units: i + 1 }),
                    })),
                });
            }
            if (path === prefix + "/checks") {
                settings = {
                    revision: 1,
                    rule: JSON.parse(String(options.body)).rule,
                };
                return Response.json(settings);
            }
        },
    });
    await page.getByRole("tab", { name: "Monitor" }).click();
    await expect
        .element(page.getByRole("button", { name: "Wrong number · 2" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Add check" }).click();
    const mode = page.getByRole("combobox", { name: /Expected answer/ });
    await mode.selectOptions("order_release");
    await expect
        .element(page.getByText(/Ship only when QA is A or B/))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Save check" }))
        .not.toBeInTheDocument();
    await mode.selectOptions("json");
    await page
        .getByLabelText(/Example reply/)
        .fill('{"id":"never-send-this-value","units":9}');
    await page.getByRole("button", { name: "Use example" }).click();
    expect(writes(h)).toHaveLength(0);
    await page
        .getByRole("button", { name: "Preview on recent replies" })
        .click();
    await expect
        .element(page.getByRole("button", { name: "Save check" }))
        .toBeVisible();
    const preview = JSON.parse(String(writes(h)[0].options.body));
    expect(preview.rule.fields).toEqual({ id: "text", units: "integer" });
    expect(JSON.stringify(preview)).not.toContain("never-send-this-value");
    await page
        .getByRole("combobox", { name: "Type for field 2" })
        .selectOptions("count");
    await expect
        .element(page.getByRole("button", { name: "Save check" }))
        .not.toBeInTheDocument();
    await page
        .getByRole("button", { name: "Preview on recent replies" })
        .click();
    await page.getByRole("button", { name: "Save check" }).click();
    await expect
        .element(page.getByRole("button", { name: "Edit check" }))
        .toBeVisible();
    expect(writes(h)).toHaveLength(3);
    expect(JSON.parse(String(writes(h)[2].options.body))).toMatchObject({
        approved: true,
        approval_digest,
        rule: { fields: { id: "text", units: "count" } },
    });
    await expect.element(page.getByText(/1 error caught/)).toBeVisible();
    await page.getByRole("button", { name: "Missing field · units 1" }).click();
    await expect
        .element(page.getByRole("button", { name: "Show all flags" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Preview 60 examples" }).click();
    await expect
        .element(page.getByRole("button", { name: "Back to monitor" }))
        .toBeVisible();
    expect(writes(h)).toHaveLength(4);
    expect(JSON.parse(String(writes(h)[3].options.body))).toEqual({
        task: "repair",
        count: 60,
        seed: expect.any(Number),
        offset: 0,
    });
    await page.getByRole("button", { name: "Back to monitor" }).click();
    await expect
        .element(page.getByRole("button", { name: "Edit check" }))
        .toBeVisible();
});

it("practices a saved numeric rule without copying traffic or saving training data", async () => {
    const counts = {
        requests: 0,
        checked: 0,
        flagged: 0,
        caught: 0,
        missed: 0,
        false_alarms: 0,
        correct_passes: 0,
    };
    const numeric = {
        task: "compare",
        input_format: "json",
        left: "Budget",
        right: "Expense",
        yes: "approve",
        no: "defer",
    };
    const h = await show({
        data: { endpoints: [orders()] },
        route: (path, options) => {
            if (path.includes("/monitor?")) {
                const endpoint = {
                    endpoint: "orders-v1",
                    endpoint_digest: "a".repeat(64),
                };
                return Response.json({
                    ...endpoint,
                    requests: 0,
                    target_ms: 1000,
                    answer_checks: {
                        ...endpoint,
                        scope: "available",
                        settings: {
                            revision: 1,
                            rule: {
                                mode: "numeric",
                                numeric,
                                fields: {},
                                labels: [],
                            },
                        },
                        results: {
                            current: counts,
                            previous: counts,
                            reasons: [],
                            flags: [],
                        },
                    },
                });
            }
            if (path === "/v1/data/synthetic-examples") {
                return Response.json({
                    recipe: JSON.parse(String(options.body)),
                    version: "numeric-json-v1",
                    count: 60,
                    edge_cases: 30,
                    evidence_kind: "synthetic",
                    metric: "exact_match",
                    model_requests: 0,
                    rows: Array.from({ length: 60 }, (_, i) => ({
                        row: i + 1,
                        group: i.toString(16).padStart(64, "0"),
                        prompt: JSON.stringify({ Budget: i, Expense: 30 }),
                        answer: i >= 30 ? "approve" : "defer",
                    })),
                });
            }
        },
    });
    await page.getByRole("tab", { name: "Monitor" }).click();
    await page
        .getByRole("button", { name: "Preview 60 cases for this rule" })
        .click();
    await expect
        .element(page.getByRole("button", { name: "Back to monitor" }))
        .toBeVisible();
    expect(writes(h)).toHaveLength(1);
    expect(JSON.parse(String(writes(h)[0].options.body))).toEqual({
        ...numeric,
        count: 60,
        offset: 0,
        pairs: false,
        edge_percent: 50,
        seed: expect.any(Number),
    });
});

it("shows the saved run name in Monitor while querying its exact endpoint", async () => {
    const id = "00ab12cd" + "7".repeat(24),
        name = "managed-" + id;
    const h = await show({
        data: { endpoints: [endpoint(name, { model: name })] },
    });
    h.studio.managed.items = [
        {
            id,
            request: {
                name: "Stock review",
                model: "Qwen3-4B",
                recipe: { method: "sft" },
            },
        },
    ];
    await page.getByRole("tab", { name: "Monitor" }).click();
    const select = page.getByRole("combobox", {
        name: "Endpoint",
        exact: true,
    });
    await expect.element(select).toHaveTextContent("Stock review");
    expect(select.element().textContent).not.toContain(name);
    expect(
        h.calls.some(({ path }) =>
            path.startsWith("/v1/inference/endpoints/" + name + "/monitor?"),
        ),
    ).toBe(true);
});
