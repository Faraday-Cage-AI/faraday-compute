import { afterEach, beforeEach, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { resolve } from "$app/paths";
import { memberChatPath } from "#lib/session/company.ts";
import ChatView from "./chat-view.svelte";
import { chatMessages } from "./chat.svelte.ts";
import {
    chatHarness,
    completion,
    grant,
    openChat,
    status,
} from "./testing/fixtures.ts";

beforeEach(async () => {
    await page.viewport(1280, 800);
});

afterEach(() => {
    document.body.replaceChildren();
});

async function show(prepare?: (h: ReturnType<typeof chatHarness>) => void) {
    const h = chatHarness();
    prepare?.(h);
    render(ChatView, { chat: h.chat });
    await h.chat.open();
    return h;
}

const message = () => page.getByRole("textbox", { name: "Message" });
const send = () => page.getByRole("button", { name: "Send" });

it("shows the member, the grant and its policy", async () => {
    await show();
    await expect.element(page.getByText("member@example.com")).toBeVisible();
    await expect
        .element(page.getByRole("combobox", { name: "Model" }))
        .toHaveValue("support-assistant");
    await expect.element(page.getByText("12 requests left")).toBeVisible();
    await expect.element(page.getByText("$4.50 available")).toBeVisible();
    await expect.element(message()).toHaveFocus();
    await expect.element(message()).toHaveAttribute("maxlength", "500");
    await expect
        .element(page.getByText("Only this message is sent."))
        .toBeVisible();
    await expect.element(send()).toBeDisabled();

    const policy = page.getByRole("button", {
        name: "$0.05 reserved per request · Recording metadata",
    });
    await expect.element(policy).toHaveAttribute("aria-expanded", "false");
    await expect
        .element(page.getByText(/policy-7 · 7 days retention/))
        .not.toBeVisible();
    await policy.click();
    await expect.element(policy).toHaveAttribute("aria-expanded", "true");
    await expect
        .element(page.getByText(/policy-7 · 7 days retention/))
        .toBeVisible();
    await expect.element(page.getByText(/^Access ends /)).toBeVisible();

    await page
        .getByRole("combobox", { name: "Model" })
        .selectOptions("review-assistant");
    await expect
        .element(
            page.getByRole("button", {
                name: "$0.20 reserved per request · Recording content",
            }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("link", { name: "Reopen Studio" }))
        .not.toBeInTheDocument();
});

it("sends with Enter, adds a newline with Shift+Enter and shows the reply as text", async () => {
    const h = await show((h) => {
        h.route = (call) =>
            call.method === "POST"
                ? {
                      ...completion(
                          String(call.headers?.["Idempotency-Key"]),
                          '<img src="x" alt="reply-image"> **bold**',
                      ),
                  }
                : call.path === "/v1/inference/credentials/self"
                  ? grant({
                        contracts: [
                            {
                                ...grant().contracts[0],
                                endpoint: "<b>model</b>",
                            },
                        ],
                    })
                  : h.normal(call);
    });
    await message().click();
    await userEvent.keyboard("First line");
    await userEvent.keyboard("{Shift>}{Enter}{/Shift}");
    await userEvent.keyboard("<script>second</script>");
    expect(h.posts()).toHaveLength(0);
    await expect
        .element(message())
        .toHaveValue("First line\n<script>second</script>");
    await expect.element(send()).toBeEnabled();
    await userEvent.keyboard("{Enter}");

    const log = page.getByRole("log", { name: "Requests" });
    await expect
        .element(log.getByText('<img src="x" alt="reply-image"> **bold**'))
        .toBeVisible();
    expect(h.posts()).toHaveLength(1);
    expect(h.posts()[0].body).toEqual({
        model: "<b>model</b>",
        messages: [
            { role: "user", content: "First line\n<script>second</script>" },
        ],
    });
    await expect.element(log.getByText("You")).toBeVisible();
    await expect
        .element(log.getByText("First line <script>second</script>"))
        .toBeVisible();
    await expect.element(log.getByText("<b>model</b>")).toBeVisible();
    const receipt = log.getByText("840 ms · Receipt");
    await expect.element(receipt).toBeVisible();
    expect(log.element().querySelector("details")?.open).toBe(false);
    expect(document.querySelector("img[alt='reply-image']")).toBeNull();
    expect(document.querySelector("article b, article script")).toBeNull();
    await expect.element(message()).toHaveValue("");
    await expect.element(message()).toHaveFocus();

    await receipt.click();
    await expect.element(log.getByText("request-1")).toBeVisible();

    await page.getByRole("button", { name: "Clear" }).click();
    await expect.element(log.getByText("You")).not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Clear" }))
        .not.toBeInTheDocument();
});

it("disables sending while a reply is pending", async () => {
    let release!: (value: unknown) => void;
    const h = await show((h) => {
        h.route = (call) =>
            call.method === "POST"
                ? new Promise((settle) => (release = settle))
                : h.normal(call);
    });
    await message().fill("Hello");
    await send().click();
    await expect.element(send()).toBeDisabled();
    await expect.element(message()).toBeDisabled();
    await expect
        .element(page.getByRole("combobox", { name: "Model" }))
        .toBeDisabled();
    await expect.element(page.getByText(chatMessages.waiting)).toBeVisible();
    await userEvent.keyboard("{Enter}");
    expect(h.posts()).toHaveLength(1);
    release(completion("request-1"));
    await expect.element(send()).toBeDisabled();
    await expect.element(message()).toBeEnabled();
});

it("keeps an unknown outcome and checks it without sending again", async () => {
    const h = await show((h) => {
        h.route = (call) =>
            call.method === "POST"
                ? status(500)
                : call.path === "/v1/inference/requests/request-1"
                  ? { id: "request-1", status: "completed" }
                  : h.normal(call);
    });
    await message().fill("Hello");
    await send().click();
    await expect
        .element(page.getByText(chatMessages.unknownOutcome))
        .toBeVisible();
    await expect.element(send()).toBeDisabled();
    await page.getByRole("button", { name: "Check request" }).click();
    await expect
        .element(
            page.getByText("Request completed. The reply cannot be replayed."),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Check request" }))
        .not.toBeInTheDocument();
    await expect.element(message()).toHaveValue("");
    expect(h.posts()).toHaveLength(1);
});

it("blocks sending when the allowance does not cover a request", async () => {
    await show((h) => {
        h.route = (call) =>
            call.path === "/v1/inference/credentials/self"
                ? grant({ available_usd: "0.01" })
                : h.normal(call);
    });
    await expect.element(page.getByText(chatMessages.blocked)).toBeVisible();
    await message().fill("Hello");
    await expect.element(send()).toBeDisabled();
});

it("closes with a link back to Studio when access changes", async () => {
    await show((h) => {
        h.route = (call) =>
            call.method === "POST" ? status(403) : h.normal(call);
    });
    await message().fill("PRIVATE-PROMPT");
    await send().click();
    await expect
        .element(page.getByText(chatMessages.accessChanged))
        .toBeVisible();
    const reopen = page.getByRole("link", { name: "Reopen Studio" });
    await expect.element(reopen).toHaveAttribute("href", resolve("/(app)"));
    await expect.element(message()).not.toBeInTheDocument();
    await expect
        .element(page.getByText("member@example.com"))
        .not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain("PRIVATE-PROMPT");
});

it("closes when the page is hidden", async () => {
    const h = await openChat(chatHarness(), "PRIVATE-PROMPT");
    render(ChatView, { chat: h.chat });
    await expect.element(message()).toHaveValue("PRIVATE-PROMPT");
    window.dispatchEvent(new PageTransitionEvent("pagehide"));
    await expect.element(page.getByText(chatMessages.pageHidden)).toBeVisible();
    await expect.element(message()).not.toBeInTheDocument();
});

it("explains a refused session", async () => {
    await show((h) => {
        h.route = (call) =>
            call.path === "/v1/session"
                ? { ...(h.normal(call) as object), role: "operator" }
                : h.normal(call);
    });
    await expect.element(page.getByText(chatMessages.noAccess)).toBeVisible();
    await expect
        .element(page.getByRole("link", { name: "Reopen Studio" }))
        .toBeVisible();
});

it("sends members to the chat route Studio resolves", () => {
    expect(memberChatPath).toBe(resolve("/chat"));
});
