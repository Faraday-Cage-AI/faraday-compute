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

const noLimit = {
    revision: 0,
    period_start: "2026-11-01",
    next_reset: "2026-12-01",
    reset_day: 1,
    recorded_usd: "2",
    held_usd: "1",
    storage_reserve_usd: "0",
    usage: {},
    projects: [],
};
function view(path: string, summary: object) {
    return response(
        200,
        path.endsWith("/contact")
            ? contact
            : path.endsWith("/workspace-budget")
              ? noLimit
              : summary,
    );
}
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
    h.route = async (path) => view(path, summary);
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
    await expect.element(button("Save contact")).toBeDisabled();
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
    await select.selectOptions("");
    await expect.element(button("Remove contact")).toBeEnabled();
});

it("shows amounts, credit, authorizations and refunds separately on a phone", async () => {
    await page.viewport(375, 812);
    const row = { created: 1730000000, currency: "usd" };
    show("admin", {
        state: "linked",
        has_contact: true,
        has_payment_method: true,
        credits: { jpy: 2500 },
        next_invoice_debits: { usd: 300 },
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
                refund_activity: {
                    pending: 100,
                    requires_action: 200,
                    failed: 300,
                    canceled: 400,
                },
                status: "succeeded",
            },
            { ...row, amount_capturable: 3900, status: "requires_capture" },
            { ...row, status: "requires_payment_method", declined: true },
            { ...row, status: "requires_payment_method" },
        ],
    });
    for (const text of [
        "Credit for next invoice",
        "¥2,500",
        "Added to next invoice",
        "$3.00",
        "$5.00 due",
        "$12.99 collected",
        "$1.99 refunded",
        "$1.00 refund pending",
        "$2.00 refund needs action",
        "$3.00 refund failed",
        "$4.00 refund canceled",
        "$39.00 on hold",
        "Card declined",
        "Payment method needed",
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
    h.route = async (path) => view(path, { state: "disabled" });
    h.studio.workspaceId = "ws-abcdabcdabcdabcd";
    h.studio.epoch++;
    await tick();
    pending.resolve(response(200, { url: safe }));
    await expect.element(page.getByText(/Online billing is off/)).toBeVisible();
    expect(
        h.calls
            .slice(-3)
            .map((c) => c.path)
            .sort(),
    ).toEqual(
        ["billing", "billing/contact", "workspace-budget"].map(
            (path) => "/w/ws-abcdabcdabcdabcd/v1/" + path,
        ),
    );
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
    h.route = async (path) => view(path, { state: "unlinked" });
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

it("rechecks an incomplete refund without charging or adding it to a future invoice", async () => {
    const payment = {
        created: 1730000000,
        currency: "usd",
        status: "succeeded",
        amount_received: 650,
        amount_refunded: null,
    };
    const h = show("admin", {
        ...watching,
        next_invoice_debits: { eur: 25 },
        payments: [payment],
    });
    await expect.element(page.getByText("€0.25")).toBeVisible();
    await expect
        .element(page.getByText("Refund total unavailable"))
        .toBeVisible();
    await expect.element(page.getByText("$6.50 collected")).toBeVisible();
    expect(page.getByText(/refunded/i).elements()).toHaveLength(0);
    h.route = async (path) =>
        view(path, {
            ...watching,
            next_invoice_debits: {},
            payments: [{ ...payment, amount_refunded: 650 }],
        });
    await button("Refresh").click();
    await expect.element(page.getByText("$6.50 refunded")).toBeVisible();
    await expect
        .element(page.getByText("Refund total unavailable"))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText("Added to next invoice"))
        .not.toBeInTheDocument();
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
});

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
    h.route = async (path) => view(path, { state: "disabled" });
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

const documents = {
    ...watching,
    invoices: [
        {
            document: "a".repeat(64),
            currency: "usd",
            total: 2000,
            status: "paid",
            number: "FC-27",
            created: 1730000000,
        },
    ],
    payments: [
        {
            document: "b".repeat(64),
            currency: "usd",
            amount_received: 2000,
            amount_refunded: 300,
            status: "succeeded",
            created: 1730000000,
        },
    ],
};
const pdf = "https://pay.stripe.com/invoice/acct_test/test_example/pdf?s=ap";
const receipt = "https://pay.stripe.com/receipts/payment/test_example";

it("opens only the chosen document after an explicit request", async () => {
    await page.viewport(375, 812);
    const h = show("admin", documents);
    const invoice = button("Invoice PDF for FC-27");
    const payment = page.getByRole("button", { name: /^Receipt for/ });
    await expect.element(payment).toBeVisible();
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
    expect(document.querySelector("a[href*='stripe.com']")).toBeNull();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await invoice.click();
    await expect.element(payment).toBeDisabled();
    pending.resolve(response(200, { url: pdf }));
    await until(() => h.assigned.length === 1);
    h.route = async () => response(200, { url: receipt });
    await payment.click();
    await until(() => h.assigned.length === 2);
    expect(h.assigned).toEqual([pdf, receipt]);
    const requests = h.calls.filter((c) => c.options.method === "POST");
    expect(requests.map((c) => c.path)).toEqual([
        "/v1/billing/document",
        "/v1/billing/document",
    ]);
    expect(requests.map((c) => JSON.parse(String(c.options.body)))).toEqual([
        { kind: "invoice", reference: "a".repeat(64) },
        { kind: "receipt", reference: "b".repeat(64) },
    ]);
});

it("discards a late receipt after workspace access changes", async () => {
    const h = show("admin", documents);
    const payment = page.getByRole("button", { name: /^Receipt for/ });
    await expect.element(payment).toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await payment.click();
    await until(() => pending.requested);
    h.studio.workspace!.workspace_role = "operator";
    await tick();
    pending.resolve(response(200, { url: receipt }));
    await expect.element(page.getByText(/Ask a workspace admin/)).toBeVisible();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(h.assigned).toEqual([]);
});

it("does not follow a mismatched receipt and clears the old financial rows", async () => {
    const h = show("admin", documents);
    const invoice = button("Invoice PDF for FC-27");
    await expect.element(invoice).toBeVisible();
    h.route = async () => response(200, { url: receipt });
    await invoice.click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Couldn’t open this document");
    await expect.element(invoice).not.toBeInTheDocument();
    expect(h.assigned).toEqual([]);
});

it("calculates room after existing holds in Billing without changing a cap or collecting a payment", async () => {
    await page.viewport(320, 780);
    const h = show("admin", { state: "disabled" });
    await expect
        .element(page.getByText("$2.00 recorded · $1.00 on hold"))
        .toBeVisible();
    await button("Set monthly budget").click();
    const dialog = page.getByRole("dialog");
    const limit = dialog.getByLabelText("Monthly limit (USD)");
    await limit.fill("1");
    await expect
        .element(dialog.getByText(/exceed this limit by \$2.00/))
        .toBeVisible();
    await button("Calculate limit").click();
    await dialog.getByLabelText("Desired balance (USD)").fill("2.3725");
    await expect.element(button("Save budget")).toBeDisabled();
    await expect.element(limit).toHaveValue("1");
    await button("Use $5.3725 limit").click();
    await expect.element(limit).toHaveValue("5.3725");
    await expect
        .element(dialog.getByText("$2.3725", { exact: true }))
        .toBeVisible();
    await expect.element(button("Save budget")).toBeEnabled();
    await button("Cancel").click();
    await expect.element(button("Set monthly budget")).toBeEnabled();
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
    expect(h.assigned).toEqual([]);
});

it("saves a workspace and project limit on Billing without enrolling or creating an invoice", async () => {
    await page.viewport(375, 812);
    const h = show("admin", { state: "disabled" });
    await button("Set monthly budget").click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabelText("Monthly limit (USD)").fill("12");
    await button("Add project").click();
    await dialog.getByLabelText("Project name 1").fill("lab");
    await dialog.getByLabelText("Project limit in USD 1").fill("4");
    expect(h.studio.polls.has("budget.summary")).toBe(false);
    const projects = [{ project: "lab", limit_usd: "4" }];
    const saved = {
        ...noLimit,
        // A rolled-back write consumed the first identity value.
        revision: 2,
        limit_usd: "12",
        available_usd: "9",
        status: "ok",
        projects: [{ ...projects[0], status: "near", available_usd: "0.25" }],
    };
    h.route = async () => response(200, saved);
    await button("Save budget").click();
    await expect.element(page.getByText("$9.00 left of $12.00")).toBeVisible();
    await expect.element(page.getByText(/1 project limit/)).toBeVisible();
    await expect.element(button("Edit budget")).toBeEnabled();
    expect(h.studio.workspace?.budget_alert?.project).toBe("lab");
    const writes = h.calls.filter((c) => c.options.method === "POST");
    expect(writes.map((c) => c.path)).toEqual(["/v1/workspace-budget"]);
    expect(JSON.parse(String(writes[0].options.body))).toEqual({
        limit_usd: "12",
        projects,
        expected_revision: 0,
        reset_day: 1,
        storage_reserve_usd: "0",
    });
    expect(h.assigned).toHaveLength(0);
    expect(h.studio.polls.has("budget.summary")).toBe(true);
    h.route = async () => response(503, {});
    expect(await h.tick()).toBe(6500); // Dismiss the save confirmation.
    expect(await h.tick()).toBe(30000);
    await expect.element(button("Edit budget")).toBeDisabled();
    await expect
        .element(page.getByText("$9.00 left of $12.00"))
        .not.toBeInTheDocument();
    h.route = async () =>
        response(200, {
            ...saved,
            available_usd: "7",
            storage_reserve_usd: "1.99",
            archive_reserve_usd: "0.01",
        });
    await button("Refresh budget").click();
    await expect.element(page.getByText("$7.00 left of $12.00")).toBeVisible();
    await expect
        .element(page.getByText(/\$2.00 reserved for storage/))
        .toBeVisible();
    expect(h.calls.every((c) => !c.path.includes("history"))).toBe(true);
});

it("keeps the budget usable if Stripe is unavailable and drops a draft on demotion", async () => {
    const h = show();
    await expect.element(button("Set monthly budget")).toBeEnabled();
    h.route = async (path) =>
        path.endsWith("/workspace-budget")
            ? response(200, noLimit)
            : response(502, {});
    await button("Refresh").click();
    await expect.element(page.getByText(/Couldn’t load billing/)).toBeVisible();
    await button("Set monthly budget").click();
    await page.getByLabelText("Monthly limit (USD)").fill("12");
    h.studio.workspace!.workspace_role = "operator";
    await expect.element(button("Save budget")).not.toBeInTheDocument();
    await expect.element(button("Set monthly budget")).not.toBeInTheDocument();
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
    expect(h.studio.polls.has("budget.summary")).toBe(false);
});

const hosted = "https://invoice.stripe.com/i/acct_example/test_reissued?s=em";
const due = {
    ...documents.invoices[0],
    status: "open",
    amount_remaining: 1250,
    next_payment_attempt: 1798399100,
    review: "c".repeat(64),
};
const onlyOpen = "/v1/billing?invoice_status=open";
const review = () => button("Review on Stripe for FC-27, $12.50 due");

it("finds older outstanding invoices and opens the exact hosted review only on request", async () => {
    await page.viewport(320, 690);
    const h = show("admin", { ...watching, more_invoices: true });
    await expect.element(button("Show open")).toBeVisible();
    h.route = async (url) =>
        url === onlyOpen
            ? response(200, {
                  ...documents,
                  invoice_status: "open",
                  invoices: [due],
              })
            : view(url, documents);
    await button("Show open").click();
    await expect.element(review()).toBeVisible();
    await expect.element(button("Show recent")).toBeVisible();
    await expect.element(page.getByText(/Next attempt/)).toBeVisible();
    await button("Refresh").click();
    await until(() => h.calls.filter((c) => c.path === onlyOpen).length === 2);
    await expect.element(review()).toBeEnabled();
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
    expect(h.assigned).toEqual([]);
    expect(document.querySelector("a[href*='stripe.com']")).toBeNull();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(320);
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await review().click();
    await until(() => pending.requested);
    await expect.element(button("Show recent")).toBeDisabled();
    const write = h.calls.at(-1)!;
    expect(write.path).toBe("/v1/billing/document");
    expect(JSON.parse(String(write.options.body))).toEqual({
        kind: "hosted_invoice",
        reference: due.review,
        invoice_status: "open",
    });
    pending.resolve(response(200, { url: hosted }));
    await until(() => h.assigned.length === 1);
    expect(h.assigned).toEqual([hosted]);
    // Browser Back must re-read this filter. A paid invoice should disappear.
    h.route = async (url) =>
        url === onlyOpen
            ? response(200, { ...watching, invoice_status: "open" })
            : view(url, documents);
    window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
    );
    await expect.element(page.getByText("No open invoices.")).toBeVisible();
    await button("Show recent").click();
    await expect.element(button("Invoice PDF for FC-27")).toBeVisible();
    expect(h.calls.at(-1)?.path).toBe("/v1/billing");
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(1);
});

it("refreshes a changed invoice once without opening or retrying the old selection", async () => {
    const h = show("admin", { ...documents, invoices: [due] });
    await expect.element(review()).toBeVisible();
    const before = h.calls.length;
    h.route = async (path) =>
        path.endsWith("/document")
            ? response(409, { detail: "Balance has changed" })
            : response(200, {
                  ...documents,
                  invoices: [
                      {
                          ...due,
                          amount_remaining: 175,
                          review: "d".repeat(64),
                          next_payment_attempt: undefined,
                          due_date: 1798399100,
                      },
                  ],
              });
    await review().click();
    await expect.element(page.getByText(/invoice changed/)).toBeVisible();
    await expect.element(review()).not.toBeInTheDocument();
    await expect.element(page.getByText(/^Due /)).toBeVisible();
    await expect
        .element(page.getByText("$20.00 total", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText(/Next attempt/))
        .not.toBeInTheDocument();
    await expect
        .element(button("Review on Stripe for FC-27, $1.75 due"))
        .toBeVisible();
    expect(h.calls.slice(before).map((c) => c.path)).toEqual([
        "/v1/billing/document",
        "/v1/billing",
    ]);
    expect(h.assigned).toEqual([]);
});

it("rejects an unconfirmed filter and never offers review on closed invoices", async () => {
    const h = show("admin", {
        ...documents,
        invoices: [
            { ...due, status: "paid" },
            { ...due, amount_remaining: 0 },
        ],
    });
    await expect.element(button("Show open")).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: /Review on Stripe/ }))
        .not.toBeInTheDocument();
    await button("Show open").click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Couldn’t load billing");
    expect(h.assigned).toEqual([]);
});

it("discards a hosted review link when the admin switches workspaces", async () => {
    const h = show("admin", { ...documents, invoices: [due] });
    await expect.element(review()).toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await review().click();
    await until(() => pending.requested);
    h.route = async (path) => view(path, { state: "disabled" });
    h.studio.workspaceId = "ws-abcdabcdabcdabcd";
    h.studio.epoch++;
    await tick();
    pending.resolve(response(200, { url: hosted }));
    await expect.element(page.getByText(/Online billing is off/)).toBeVisible();
    expect(h.assigned).toEqual([]);
});

const newest = {
    ...documents,
    next_invoice_after: "inv=",
    next_payment_after: "pay=",
};
const pastInvoices = {
    ...newest,
    invoices: [{ ...documents.invoices[0], number: "FC-17" }],
    invoice_after: "inv=",
    next_invoice_after: undefined,
};

it("keeps separate positions for invoices and receipts through filters and Back", async () => {
    await page.viewport(320, 690);
    const h = show("admin", newest);
    await expect.element(button("Newer invoices")).toBeDisabled();
    h.route = async () => response(200, pastInvoices);
    await button("Older invoices").click();
    await expect.element(button("Invoice PDF for FC-17")).toBeEnabled();
    expect(h.calls.at(-1)?.path).toBe("/v1/billing?invoice_after=inv%3D");
    await expect.element(button("Older invoices")).toBeDisabled();
    const pastPayments = {
        payment_after: "pay=",
        next_payment_after: undefined,
        payments: [{ ...documents.payments[0], amount_received: 500 }],
    };
    h.route = async () => response(200, { ...pastInvoices, ...pastPayments });
    await button("Older payments").click();
    await expect.element(button("Newer payments")).toBeEnabled();
    expect(h.calls.at(-1)?.path).toBe(
        "/v1/billing?invoice_after=inv%3D&payment_after=pay%3D",
    );
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(320);
    h.route = async () => response(200, { url: pdf });
    await button("Invoice PDF for FC-17").click();
    await until(() => h.assigned.length === 1);
    expect(JSON.parse(String(h.calls.at(-1)?.options.body))).toEqual({
        kind: "invoice",
        reference: documents.invoices[0].document,
        after: "inv=",
    });
    const open = {
        ...newest,
        ...pastPayments,
        invoice_status: "open",
        invoices: [due],
        next_invoice_after: "due",
    };
    h.route = async () => response(200, open);
    await button("Show open").click();
    await expect.element(review()).toBeEnabled();
    expect(h.calls.at(-1)?.path).toBe(onlyOpen + "&payment_after=pay%3D");
    await expect.element(button("Newer invoices")).toBeDisabled();
    h.route = async () =>
        response(200, {
            ...open,
            invoice_after: "due",
            next_invoice_after: undefined,
        });
    await button("Older invoices").click();
    await expect.element(button("Newer invoices")).toBeEnabled();
    const path = onlyOpen + "&invoice_after=due&payment_after=pay%3D";
    expect(h.calls.at(-1)?.path).toBe(path);
    window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
    );
    await expect.element(review()).toBeEnabled();
    expect(h.calls.filter((c) => c.path === path)).toHaveLength(2);
    h.route = async () => response(200, { url: hosted });
    await review().click();
    await until(() => h.assigned.length === 2);
    expect(JSON.parse(String(h.calls.at(-1)?.options.body))).toEqual({
        kind: "hosted_invoice",
        reference: due.review,
        invoice_status: "open",
        after: "due",
    });
    h.route = async () => response(200, { url: receipt });
    await page.getByRole("button", { name: /^Receipt for/ }).click();
    await until(() => h.assigned.length === 3);
    expect(JSON.parse(String(h.calls.at(-1)?.options.body))).toEqual({
        kind: "receipt",
        reference: documents.payments[0].document,
        after: "pay=",
    });
    expect(h.assigned).toEqual([pdf, hosted, receipt]);
    h.route = async () => response(200, { ...open, invoices: [] });
    await button("Newer invoices").click();
    await expect.element(page.getByText("No open invoices.")).toBeVisible();
    expect(h.calls.at(-1)?.path).toBe(onlyOpen + "&payment_after=pay%3D");
});

it("recovers from an expired page with one read and keeps the open filter", async () => {
    const h = show("admin", newest);
    await expect.element(button("Show open")).toBeEnabled();
    const open = { ...newest, invoice_status: "open", invoices: [due] };
    h.route = async (url) =>
        url === onlyOpen
            ? response(200, open)
            : response(409, { detail: "expired" });
    await button("Show open").click();
    await expect.element(review()).toBeEnabled();
    const before = h.calls.length;
    await button("Older invoices").click();
    await expect
        .element(page.getByText(/Showing the newest entries/))
        .toBeVisible();
    await expect.element(button("Newer invoices")).toBeDisabled();
    expect(h.calls.slice(before).map((c) => c.path)).toEqual([
        onlyOpen + "&invoice_after=inv%3D",
        onlyOpen,
    ]);
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
    expect(h.assigned).toEqual([]);
});

it("drops mismatched pages and ignores a late page after losing billing access", async () => {
    const h = show("admin", newest);
    await button("Older invoices").click();
    await expect.element(page.getByText(/Couldn’t load billing/)).toBeVisible();
    await expect
        .element(button("Invoice PDF for FC-27"))
        .not.toBeInTheDocument();
    await button("Refresh").click();
    await expect.element(button("Older invoices")).toBeEnabled();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await button("Older invoices").click();
    await until(() => pending.requested);
    h.studio.workspace!.workspace_role = "viewer";
    await expect.element(page.getByText(/Ask a workspace admin/)).toBeVisible();
    pending.resolve(response(200, pastInvoices));
    await tick();
    await expect
        .element(button("Invoice PDF for FC-17"))
        .not.toBeInTheDocument();
    h.route = async (url) => view(url, newest);
    h.studio.workspace!.workspace_role = "admin";
    await expect.element(button("Invoice PDF for FC-27")).toBeEnabled();
    await expect.element(button("Newer invoices")).toBeDisabled();
    expect(
        h.calls.every(
            (c) => !c.path.includes("payment_after") && !c.options.method,
        ),
    ).toBe(true);
});

it("brings a changed receipt into view on its page and never retries the click", async () => {
    await page.viewport(320, 690);
    const h = show("admin", newest);
    await expect.element(button("Older payments")).toBeEnabled();
    const history = {
        ...documents,
        payment_after: "pay=",
        payments: [{ ...documents.payments[0], amount_received: 2500 }],
    };
    h.route = async () => response(200, history);
    await button("Older payments").click();
    const receipt = page.getByRole("button", { name: /^Receipt for \$25/ });
    await expect.element(receipt).toBeEnabled();
    const before = h.calls.length;
    h.route = async (url) =>
        url.endsWith("/document")
            ? response(409, { detail: "Replaced receipt" })
            : response(200, { ...history, payments: [] });
    await receipt.click();
    await expect.element(page.getByText(/receipt changed/)).toHaveFocus();
    await expect.element(receipt).not.toBeInTheDocument();
    expect(h.calls.slice(before).map((c) => c.path)).toEqual([
        "/v1/billing/document",
        "/v1/billing?payment_after=pay%3D",
    ]);
    expect(h.assigned).toEqual([]);
});
