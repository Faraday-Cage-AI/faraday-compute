import { randomBytes } from "node:crypto";
import {
    connect,
    expectSignedOutGate,
    navigation,
    notice,
    token,
    url,
} from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("token mode keeps the token in memory only and asks again after a reload", async ({
    page,
    context,
}) => {
    await page.goto(url("/"));
    await expectSignedOutGate(page);
    await connect(page);

    await expect(
        page.getByRole("heading", { level: 2, name: "Open your workspace" }),
    ).toBeHidden();
    await expect(page.getByText(/^Updated \d/)).toBeVisible();
    await expect(
        page.getByRole("button", { name: "Refresh workspace" }),
    ).toBeEnabled();
    const nav = await navigation(page);
    await expect(nav.getByText("Connected", { exact: true })).toBeVisible();
    await expect(nav.getByRole("button", { name: "Disconnect" })).toBeVisible();
    await expect(nav.getByText("studio-e2e", { exact: true })).toBeVisible();
    await page.keyboard.press("Escape");

    expect(page.url()).not.toContain(token);
    const stored = await page.evaluate(() => ({
        local: Object.keys(localStorage),
        session: Object.keys(sessionStorage),
        cookie: document.cookie,
        values: [
            ...Object.values(localStorage),
            ...Object.values(sessionStorage),
        ].join(" "),
    }));
    expect(
        stored.local.filter((key) => key !== "faraday.sidebar.compact"),
    ).toEqual([]);
    expect(
        stored.session.filter((key) => key !== "faraday.studio.signin-at"),
    ).toEqual([]);
    expect(stored.values).not.toContain(token);
    expect(stored.cookie).toBe("");
    expect(await context.cookies()).toEqual([]);

    await page.reload();
    await expectSignedOutGate(page);
    await expect(page.getByText("No data loaded")).toBeVisible();
    await expect(
        page.getByRole("button", { name: "Refresh workspace" }),
    ).toBeDisabled();
});

test("disconnecting clears the workspace and announces it", async ({
    page,
}) => {
    await page.goto(url("/data"));
    await connect(page);
    const nav = await navigation(page);
    await nav.getByRole("button", { name: "Disconnect" }).click();

    await expect(
        notice(page, "Disconnected. Token and loaded records cleared."),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expectSignedOutGate(page);
    await expect(page.getByText("No data loaded")).toBeVisible();
});

test("a wrong token shows the error in the dialog and stays disconnected", async ({
    page,
}) => {
    await page.goto(url("/"));
    await page.getByRole("button", { name: "Connect to instance" }).click();
    const dialog = page.getByRole("dialog", {
        name: "Connect to this instance",
    });
    const field = dialog.getByLabel("Operator token");
    await expect(field).toBeFocused();
    await field.fill(randomBytes(32).toString("hex"));
    await dialog.getByRole("button", { name: "Connect", exact: true }).click();

    await expect(dialog.getByRole("alert")).toHaveText(
        "Token not accepted. Check the token for this instance.",
    );
    await expect(field).toHaveValue("");
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expectSignedOutGate(page);
});

test("the search shortcut asks for a connection, then searches pages and records", async ({
    page,
}) => {
    await page.goto(url("/"));
    await expectSignedOutGate(page);
    await page.keyboard.press("ControlOrMeta+k");
    const connectDialog = page.getByRole("dialog", {
        name: "Connect to this instance",
    });
    await expect(connectDialog).toBeVisible();
    await connectDialog.getByLabel("Operator token").fill(token);
    await connectDialog
        .getByRole("button", { name: "Connect", exact: true })
        .click();
    await expect(notice(page, "Connected.")).toBeVisible();

    await page.keyboard.press("ControlOrMeta+k");
    const palette = page.getByRole("dialog", { name: "Search workspace" });
    await expect(palette).toBeVisible();
    const input = palette.getByRole("combobox", {
        name: "Search names and IDs",
    });
    await expect(input).toBeFocused();
    await input.fill("train");
    await palette.getByRole("option", { name: /^Training/ }).click();

    await expect(page).toHaveURL(url("/training"));
    await expect(palette).toBeHidden();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        "Training",
    );
    await expect(page.getByRole("main")).toBeFocused();

    await page.getByRole("button", { name: /Search/ }).click();
    await expect(palette).toBeVisible();
    await expect(input).toHaveValue("");
    await input.fill("zzz-no-such-record");
    await expect(palette.getByText("No matching records.")).toBeVisible();
});

test("a gateway pause reopens training without replaying a write", async ({
    page,
    baseURL,
}) => {
    const origin = new URL(baseURL ?? "").origin;
    const methods: string[] = [];
    let checks = 0;
    await page.route(origin + "/v1/**", async (route) => {
        const req = route.request();
        methods.push(req.method());
        if (req.method() !== "GET") return route.abort();
        if (new URL(req.url()).pathname === "/v1/session") {
            if (++checks === 1)
                return route.fulfill({
                    status: 502,
                    headers: { "Retry-After": "60" },
                    body: "private gateway response",
                });
            return route.fulfill({
                json: {
                    method: "cloudflare_access",
                    email: "operator@example.com",
                    tenant: "studio-e2e",
                    role: "operator",
                    expires_at: Math.floor(Date.now() / 1000) + 3600,
                },
            });
        }
        // The test server accepts only its local token for workspace reads.
        return route.continue({
            headers: { ...req.headers(), authorization: "Bearer " + token },
        });
    });
    const now = Date.now();
    await page.clock.install({ time: now });
    await page.clock.pauseAt(now + 1000);
    await page.goto(url("/training"));
    await expect(page.getByText(/Checking again in 60 seconds/)).toBeVisible();
    await page.clock.fastForward(59000);
    expect(methods).toEqual(["GET"]);
    await page.clock.fastForward(1000);
    await page.clock.resume();
    await expect(page.getByRole("tab", { name: /^Runs/ })).toBeVisible();
    await expect(
        page.getByRole("button", { name: "Refresh workspace" }),
    ).toBeEnabled();
    expect(page.url()).toContain("/studio/training");
    expect(checks).toBe(2);
    expect(methods.every((method) => method === "GET")).toBe(true);
});
