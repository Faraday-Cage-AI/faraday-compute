import { beforeEach, expect, it } from "vitest";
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
    render(Page, { context: studioContext(h.studio) });
    return h;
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
