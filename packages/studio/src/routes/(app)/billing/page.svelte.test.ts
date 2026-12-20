import { beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { tick } from "svelte";
import { render } from "vitest-browser-svelte";
import {
    companySession,
    connectHarness,
    createHarness,
    deferred,
    response,
    until,
} from "#lib/test/studio-harness.ts";
import { studioContext } from "#lib/state/context.ts";
import Page from "./+page.svelte";

const safe = "https://billing.stripe.com/p/session/test_example";
const contact = {
    member: null,
    admins: { m: "team@example.org" },
    revision: 1,
};
const button = (name: string) =>
    page.getByRole("button", { name, exact: true });

beforeEach(async () => {
    await page.viewport(1280, 820);
});

function show(
    role: "admin" | "operator" | "viewer" = "admin",
    summary: object = { state: "unlinked" },
    company = true,
) {
    const h = connectHarness(createHarness(), { workspace_role: role });
    h.studio.page = "billing";
    if (company) {
        h.studio.token = "";
        h.studio.session = companySession();
    }
    h.route = async (path) =>
        response(200, path.endsWith("/contact") ? contact : summary);
    const screen = render(Page, { context: studioContext(h.studio) });
    return Object.assign(h, { screen });
}

it("saves the selected admin while payments are off, with no portal request", async () => {
    const h = show("admin", { state: "disabled" });
    await expect.element(page.getByText(/Online billing is off/)).toBeVisible();
    await expect
        .element(page.getByRole("link", { name: "View budgets" }))
        .toHaveAttribute("href", "/studio/budgets");
    const select = page.getByRole("combobox", { name: "Billing contact" });
    await select.selectOptions("m");
    h.route = async () =>
        response(200, { ...contact, member: "m", revision: 2 });
    await button("Save contact").click();
    await expect.element(button("Save contact")).toBeDisabled();
    const writes = h.calls.filter((c) => c.options.method === "POST");
    expect(writes).toHaveLength(1);
    expect(writes[0].path).toBe("/v1/billing/contact");
    expect(JSON.parse(String(writes[0].options.body))).toEqual({
        member: "m",
        expected_revision: 1,
    });
    expect(h.assigned).toEqual([]);
});

it("shows amounts, credit, authorizations and refunds separately on a phone", async () => {
    await page.viewport(375, 812);
    const row = { created: 1730000000, currency: "usd" };
    show("admin", {
        state: "linked",
        has_contact: true,
        has_payment_method: true,
        credits: { jpy: 2500 },
        invoices: [
            {
                ...row,
                number: "FC-001",
                status: "open",
                total: 1299,
                amount_remaining: 500,
            },
        ],
        payments: [
            {
                ...row,
                amount_received: 1299,
                amount_refunded: 199,
                status: "succeeded",
            },
            { ...row, amount_capturable: 3900, status: "requires_capture" },
        ],
    });
    for (const text of [
        "¥2,500",
        "$5.00 due",
        "$12.99 collected",
        "$1.99 refunded",
        "$39.00 on hold",
        "Stripe test mode",
    ]) {
        await expect
            .element(page.getByText(text, { exact: true }))
            .toBeVisible();
    }
    await expect.element(button("Replace payment method")).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(375);
});

it("requests a new server-bound portal only on a click", async () => {
    const h = show();
    await expect.element(button("Add payment method")).toBeVisible();
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await button("Add payment method").click();
    await expect.element(button("Opening Stripe…")).toBeDisabled();
    await expect.element(button("Set up invoice details")).toBeDisabled();
    const post = h.calls.at(-1)!;
    expect(post.path).toBe("/v1/billing/portal");
    expect(post.options.method).toBe("POST");
    expect(JSON.parse(String(post.options.body))).toEqual({
        action: "payment_method",
    });
    pending.resolve(response(200, { url: safe }));
    await until(() => h.assigned.length === 1);
    expect(h.assigned).toEqual([safe]);
});

it("ignores a late portal and refreshes both cards after switching workspaces", async () => {
    const h = show();
    await expect.element(button("Set up invoice details")).toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await button("Set up invoice details").click();
    await until(() => pending.requested);
    h.route = async (path) =>
        response(
            200,
            path.endsWith("/contact") ? contact : { state: "disabled" },
        );
    h.studio.workspaceId = "ws-abcdabcdabcdabcd";
    h.studio.epoch++;
    await tick();
    pending.resolve(response(200, { url: safe }));
    await expect.element(page.getByText(/Online billing is off/)).toBeVisible();
    expect(
        h.calls
            .slice(-2)
            .every((c) =>
                c.path.startsWith("/w/ws-abcdabcdabcdabcd/v1/billing"),
            ),
    ).toBe(true);
    expect(h.assigned).toEqual([]);
});

it("rejects an untrusted payment URL and can refresh after a failed launch", async () => {
    const h = show();
    await expect.element(button("Add payment method")).toBeVisible();
    h.route = async () =>
        response(200, {
            url: "https://billing.stripe.com.evil.invalid/p/session/test",
        });
    await button("Add payment method").click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Couldn’t open Stripe");
    expect(h.assigned).toEqual([]);
    h.route = async () => response(200, { state: "unlinked" });
    await button("Refresh").click();
    await expect.element(button("Add payment method")).toBeVisible();
});

for (const role of ["viewer", "operator", "admin"] as const) {
    it(
        "makes no billing requests for " +
            (role === "admin" ? "machine tokens" : role),
        async () => {
            const h = show(role, {}, role !== "admin");
            await tick();
            expect(h.calls).toHaveLength(0);
            await expect
                .element(button("Add payment method"))
                .not.toBeInTheDocument();
        },
    );
}

const watching = {
    state: "linked",
    event_revision: 0,
    has_payment_method: true,
    has_contact: true,
    credits: {},
    invoices: [],
    payments: [],
    more_invoices: false,
    more_payments: false,
};

it("refreshes from the provider only when the local billing revision changes", async () => {
    const h = show("admin", watching);
    await expect.element(button("Replace payment method")).toBeVisible();
    const initial = h.calls.length;
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    document.dispatchEvent(new Event("visibilitychange"));
    await until(() => pending.requested);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(h.calls).toHaveLength(initial + 1);
    expect(h.calls.at(-1)?.path).toBe("/v1/billing/revision");
    pending.resolve(response(200, { revision: 0 }));
    await tick();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(h.calls).toHaveLength(initial + 1);
    h.route = async (path) =>
        response(
            200,
            path.endsWith("/revision")
                ? { revision: 2 }
                : { ...watching, event_revision: 2, credits: { usd: 25 } },
        );
    document.dispatchEvent(new Event("visibilitychange"));
    await expect
        .element(page.getByText("$0.25", { exact: true }))
        .toBeVisible();
    expect(h.calls.slice(initial).map((c) => c.path)).toEqual([
        "/v1/billing/revision",
        "/v1/billing/revision",
        "/v1/billing",
    ]);
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
});

it("discards an old event check when a different account is opened", async () => {
    const h = show("admin", watching);
    await expect.element(button("Replace payment method")).toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    document.dispatchEvent(new Event("visibilitychange"));
    await until(() => pending.requested);
    h.route = async (path) =>
        response(
            200,
            path.endsWith("/contact") ? contact : { state: "disabled" },
        );
    h.studio.workspaceId = "ws-abcdabcdabcdabcd";
    h.studio.epoch++;
    await expect.element(page.getByText(/Online billing is off/)).toBeVisible();
    const count = h.calls.length;
    pending.resolve(response(200, { revision: 2 }));
    await tick();
    document.dispatchEvent(new Event("visibilitychange"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(h.calls).toHaveLength(count);
});

it("clears a prior account summary if the billing check fails", async () => {
    const h = show("admin", watching);
    await expect.element(button("Replace payment method")).toBeVisible();
    h.route = async () => response(403, { detail: "forbidden" });
    document.dispatchEvent(new Event("visibilitychange"));
    await expect
        .element(page.getByText(/Couldn’t check billing updates/))
        .toBeVisible();
    await expect
        .element(button("Replace payment method"))
        .not.toBeInTheDocument();
});

it("checks every 20 seconds only while the billing page is visible and mounted", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    try {
        const h = show("admin", watching);
        // Vitest's locator retries advance the fake clock. Let the initial
        // fetch settle without consuming any of the first polling period.
        await until(() =>
            document.body.innerText.includes("Replace payment method"),
        );
        h.route = async () => response(200, { revision: 0 });
        const checks = () =>
            h.calls.filter((c) => c.path === "/v1/billing/revision").length;
        await vi.advanceTimersByTimeAsync(19999);
        expect(checks()).toBe(0);
        await vi.advanceTimersByTimeAsync(1);
        expect(checks()).toBe(1);
        hidden.mockReturnValue(true);
        document.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(60000);
        expect(checks()).toBe(1);
        hidden.mockReturnValue(false);
        await vi.advanceTimersByTimeAsync(20000);
        expect(checks()).toBe(2);
        const screen = await h.screen;
        await screen.unmount();
        document.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(40000);
        expect(checks()).toBe(2);
    } finally {
        hidden.mockRestore();
        vi.useRealTimers();
    }
});
