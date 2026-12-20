import type { Page, Route } from "@playwright/test";
import { isPhone, openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

const endpoint = {
    config: {
        name: "orders-v1",
        provider: "custom",
        model: "base-model",
        base_url: "https://model.internal.example/v1",
        model_revision: "one",
        data_policy_ref: "Synthetic policy",
        limits: {
            max_requests: 20,
            max_concurrency: 1,
            max_input_chars: 1000,
            max_output_tokens: 64,
            timeout_seconds: 30,
        },
    },
    digest: "a".repeat(64),
    enabled: true,
    credential_configured: true,
    requests_remaining: 10,
    requests_used: 0,
    pending: 0,
    budget: {
        config: {
            name: "e2e-budget",
            project: "e2e",
            max_usd: "10",
            reserve_per_request_usd: "0.10",
            max_concurrency: 2,
            approval_ref: "E2E-REVIEW",
        },
        digest: "b".repeat(64),
        enabled: true,
        held_usd: "0",
        recorded_charges_usd: "0",
        available_usd: "9.5",
        over_limit_usd: "0",
        requests: 0,
        unknown_estimates: 0,
        review_required: 0,
        pending: 0,
        can_dispatch: true,
    },
};

const noAliases = { items: [], errors: [], next_cursor: null };

/** Answers the inference list reads with `endpoints`, and no model names or requests. */
async function stubInference(page: Page, origin: string, endpoints: unknown[]) {
    await page.route(`${origin}/v1/inference/endpoints`, (route) =>
        route.fulfill({ json: endpoints }),
    );
    await page.route(`${origin}/v1/inference/aliases*`, (route) =>
        route.fulfill({ json: noAliases }),
    );
    await page.route(`${origin}/v1/inference/requests`, (route) =>
        route.fulfill({ json: [] }),
    );
}

function chunk(id: string, extra: Record<string, unknown>) {
    return {
        id,
        model: "orders-v1",
        object: "chat.completion.chunk",
        choices: [],
        ...extra,
    };
}

/** A completed streamed reply for the request the browser sent, as server-sent events. */
function streamedReply(route: Route) {
    const id = route.request().headers()["idempotency-key"];
    const events = [
        chunk(id, {
            choices: [
                {
                    index: 0,
                    delta: { role: "assistant", content: "Refunds take " },
                    finish_reason: null,
                },
            ],
        }),
        chunk(id, {
            choices: [
                {
                    index: 0,
                    delta: { content: "five days." },
                    finish_reason: "stop",
                },
            ],
            faraday: {
                id,
                status: "completed",
                streaming: true,
                time_to_first_token_ms: 120,
                elapsed_ms: 840,
                usage: {
                    prompt_tokens: 12,
                    completion_tokens: 5,
                    total_tokens: 17,
                },
                estimated_token_cost_usd: 0.000123,
            },
        }),
        chunk(id, {
            usage: {
                prompt_tokens: 12,
                completion_tokens: 5,
                total_tokens: 17,
            },
        }),
    ];
    const body = [
        ...events.map((event) => `data: ${JSON.stringify(event)}\n\n`),
        "data: [DONE]\n\n",
    ].join("");
    return route.fulfill({
        status: 200,
        headers: {
            "Content-Type": "text/event-stream",
            "X-Faraday-Request-ID": id,
        },
        body,
    });
}

async function expectNoSideScroll(page: Page) {
    if (!isPhone(page)) return;
    const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
}

test("with no model connected, the playground offers setup and a sample that calls no model", async ({
    page,
    baseURL,
}) => {
    const origin = new URL(baseURL ?? "").origin;
    await stubInference(page, origin, []);
    const chats: string[] = [];
    page.on("request", (request) => {
        if (new URL(request.url()).pathname === "/v1/chat/completions")
            chats.push(request.url());
    });
    await openConnected(page, "/inference");
    await page.getByRole("tab", { name: "Playground" }).click();

    await expect(
        page.getByRole("heading", { name: "Connect a model" }),
    ).toBeVisible();
    await expect(page.getByRole("textbox", { name: "Message" })).toBeDisabled();
    await page.getByRole("button", { name: "See a sample" }).click();
    await expect(
        page.getByText("Fixed text preview. No model was called."),
    ).toBeVisible();
    await page.getByRole("button", { name: "Use an endpoint" }).click();
    await expect(
        page.getByRole("heading", { name: "Connect a model" }),
    ).toBeVisible();
    await expectNoSideScroll(page);
    expect(chats).toEqual([]);
});

test("an endpoint from the catalog streams one reply with its timing and usage", async ({
    page,
    baseURL,
}) => {
    const origin = new URL(baseURL ?? "").origin;
    await stubInference(page, origin, [endpoint]);
    const posts: { headers: Record<string, string>; body: unknown }[] = [];
    await page.route(`${origin}/v1/chat/completions`, (route) => {
        const request = route.request();
        posts.push({
            headers: request.headers(),
            body: request.postDataJSON(),
        });
        return streamedReply(route);
    });

    await openConnected(page, "/inference");
    const card = page.getByRole("article", { name: "orders-v1", exact: true });
    await card.getByRole("button", { name: "Try model" }).click();
    await expect(page.getByRole("tab", { name: "Playground" })).toHaveAttribute(
        "aria-selected",
        "true",
    );
    await expect(page.getByRole("combobox", { name: "Model" })).toHaveValue(
        "orders-v1",
    );
    const stream = page.getByRole("checkbox", { name: "Stream reply" });
    if (!(await stream.isChecked())) await stream.click();
    await expect(stream).toBeChecked();
    await expect(
        page.getByText("10 requests left", { exact: true }),
    ).toBeVisible();

    const message = page.getByRole("textbox", { name: "Message" });
    await message.fill("How long do refunds take?");
    await page.getByRole("button", { name: "Send" }).click();

    const conversation = page.getByRole("region", { name: "Conversation" });
    await expect(
        conversation.getByText("Refunds take five days.", { exact: true }),
    ).toBeVisible();
    await expect(
        conversation.getByText("How long do refunds take?", { exact: true }),
    ).toBeVisible();
    await expect(conversation.getByText(/^First text /)).toBeVisible();
    await expect(conversation.getByText("12 in · 5 out")).toBeVisible();
    await expect(message).toHaveValue("");
    await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
    await expectNoSideScroll(page);

    expect(posts).toHaveLength(1);
    expect(posts[0].body).toMatchObject({
        model: "orders-v1",
        stream: true,
        messages: [{ role: "user", content: "How long do refunds take?" }],
    });
    expect(posts[0].headers["idempotency-key"]).toMatch(/^[0-9a-f-]{36}$/);
    expect(posts[0].headers.authorization).toMatch(/^Bearer /);
});

test("a partial project hold blocks Send and a fresh balance restores the same draft", async ({
    page,
    baseURL,
}) => {
    const origin = new URL(baseURL ?? "").origin;
    const model = {
        ...endpoint,
        funded_requests: 0,
        funding_limit: "project",
        monthly_available_usd: "0.099999",
    };
    await stubInference(page, origin, [model]);
    let posts = 0;
    await page.route(origin + "/v1/chat/completions", (route) => {
        posts++;
        return route.abort();
    });
    await openConnected(page, "/inference");
    const card = page.getByRole("article", { name: "orders-v1", exact: true });
    await expect(card.getByText("0 requests left")).toBeVisible();
    await expect(card.getByText("Needs attention")).toBeVisible();
    await page.getByRole("tab", { name: "Playground" }).click();
    const message = page.getByRole("textbox", { name: "Message" });
    const send = page.getByRole("button", { name: "Send", exact: true });
    await message.fill("Keep this draft");
    await expect(send).toBeDisabled();
    await expect(
        page.getByText(
            "Project budget has $0.099999 left this month. One request needs a $0.10 hold.",
        ),
    ).toBeVisible();
    await message.press("Control+Enter");
    await expect(page.getByText(/Project budget has/)).toHaveCount(1);
    await expectNoSideScroll(page);
    model.funded_requests = 1;
    model.monthly_available_usd = "0.100000";
    await page
        .getByRole("button", { name: "Refresh usage", exact: true })
        .click();
    await expect(
        page.getByText("1 request left", { exact: true }),
    ).toBeVisible();
    await expect(send).toBeEnabled();
    await expect(message).toHaveValue("Keep this draft");
    await expect(page.getByText(/Project budget has/)).toHaveCount(0);
    model.funded_requests = 0;
    model.monthly_available_usd = "0.000000";
    await page.evaluate(() =>
        document.dispatchEvent(new Event("visibilitychange")),
    );
    await expect(send).toBeDisabled();
    await expect(page.getByText(/Project budget has .0.00 left/)).toBeVisible();
    await expect(message).toHaveValue("Keep this draft");
    expect(posts).toBe(0);
});
