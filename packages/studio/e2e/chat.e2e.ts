import type { Page, Request } from "@playwright/test";
import { url } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

const grant = {
    kind: "faraday_inference_access",
    version: 1,
    id: "4f1c0a3e-0000-4000-8000-000000000001",
    name: "chat-member",
    project: "studio-e2e",
    status: "active",
    expires_at: "2099-01-01T00:00:00+00:00",
    contracts: [
        {
            endpoint: "support-assistant",
            model: "llama-8b",
            revision: "r3",
            destination: "https://model.internal.example/v1",
            data_policy_ref: "policy-7",
            recording: { mode: "metadata", fields: [], retention_days: 7 },
            reserve_per_request_usd: "0.05",
        },
    ],
    max_input_chars: 500,
    requests_remaining: 12,
    available_usd: "4.5",
};

/** Same-origin API paths the page requested, in order. */
function apiReads(page: Page): string[] {
    const paths: string[] = [];
    page.on("request", (request: Request) => {
        const path = new URL(request.url()).pathname;
        if (path.startsWith("/v1/") || path === "/openapi.json")
            paths.push(`${request.method()} ${path}`);
    });
    return paths;
}

test("the chat page refuses a browser without a company member session", async ({
    page,
}) => {
    const reads = apiReads(page);
    await page.goto(url("/chat"));
    await expect(page).toHaveTitle("Chat · Faraday Compute");
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Chat");
    await expect(
        page.getByText(
            /^(Could not open chat\. Check your company sign-in and model access\.|Use a company account with chat access\.)$/,
        ),
    ).toBeVisible();
    await expect(
        page.getByRole("link", { name: "Reopen Studio" }),
    ).toHaveAttribute("href", /^\/studio\/?$/);
    await expect(page.getByRole("textbox", { name: "Message" })).toHaveCount(0);
    // The operator shell and its reads never load here.
    await expect(page.getByRole("navigation")).toHaveCount(0);
    await expect(
        page.getByRole("button", { name: "Connect to instance" }),
    ).toHaveCount(0);
    expect(reads).toEqual(["GET /v1/session"]);
});

test("the legacy chat address opens the chat page", async ({ page }) => {
    await page.goto(url("/chat.html"));
    await expect(page).toHaveURL(/\/studio\/chat$/);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Chat");
});

test("a member sends one message and reads the reply", async ({
    page,
    baseURL,
}) => {
    const origin = new URL(baseURL ?? "").origin;
    const reads = apiReads(page);
    const posts: { headers: Record<string, string>; body: unknown }[] = [];
    await page.route(`${origin}/v1/session`, (route) =>
        route.fulfill({
            json: {
                method: "cloudflare_access",
                email: "member@example.com",
                tenant: "studio-e2e",
                role: "member",
                expires_at: Math.floor(Date.now() / 1000) + 3600,
            },
        }),
    );
    await page.route(`${origin}/v1/inference/credentials/self`, (route) =>
        route.fulfill({ json: grant }),
    );
    await page.route(`${origin}/v1/chat/completions`, async (route) => {
        const request = route.request();
        const headers = request.headers();
        posts.push({ headers, body: request.postDataJSON() });
        await route.fulfill({
            json: {
                id: "chatcmpl-e2e",
                choices: [
                    {
                        index: 0,
                        message: {
                            role: "assistant",
                            content: "Refunds take five days.",
                        },
                    },
                ],
                faraday: {
                    id: headers["idempotency-key"],
                    status: "completed",
                    elapsed_ms: 840,
                },
            },
        });
    });

    await page.goto(url("/chat"));
    await expect(page.getByText("member@example.com")).toBeVisible();
    await expect(page.getByRole("navigation")).toHaveCount(0);
    await expect(page.getByRole("combobox", { name: "Model" })).toHaveValue(
        "support-assistant",
    );
    await expect(page.getByText("12 requests left")).toBeVisible();
    const message = page.getByRole("textbox", { name: "Message" });
    await expect(message).toBeFocused();
    await message.fill("How long do refunds take?");
    await page.getByRole("button", { name: "Send" }).click();

    const log = page.getByRole("log", { name: "Requests" });
    await expect(log.getByText("Refunds take five days.")).toBeVisible();
    await expect(log.getByText("How long do refunds take?")).toBeVisible();
    const receipt = log.getByText("840 ms · Receipt");
    const id = posts[0].headers["idempotency-key"];
    expect(id).toMatch(/^[0-9a-f-]{36}$/);
    await expect(log.getByText(id)).toBeHidden();
    await receipt.click();
    await expect(log.getByText(id)).toBeVisible();
    await receipt.click();
    await expect(log.getByText(id)).toBeHidden();
    await expect(message).toHaveValue("");

    expect(posts).toHaveLength(1);
    expect(posts[0].body).toEqual({
        model: "support-assistant",
        messages: [{ role: "user", content: "How long do refunds take?" }],
    });
    expect(posts[0].headers).toMatchObject({
        "content-type": "application/json",
        "x-faraday-csrf": "1",
        "x-faraday-member": grant.id,
        "x-faraday-queue-seconds": "15",
    });
    expect(posts[0].headers.authorization).toBeUndefined();
    expect(reads).toEqual([
        "GET /v1/session",
        "GET /v1/inference/credentials/self",
        "POST /v1/chat/completions",
        "GET /v1/inference/credentials/self",
    ]);

    const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);

    const stored = await page.evaluate(() => ({
        local: Object.keys(localStorage),
        session: Object.keys(sessionStorage),
        cookie: document.cookie,
    }));
    expect(stored).toEqual({ local: [], session: [], cookie: "" });
});
