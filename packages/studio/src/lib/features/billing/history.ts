import type { DocumentKind, Summary } from "./billing.ts";

export type BillingList = "invoices" | "payments";

export interface BillingPages {
    open: boolean;
    invoices: readonly string[];
    payments: readonly string[];
}

// Remember only opaque page positions while this workspace is open.
// Fetch fresh rows even on the way back to the newest records.
export const firstPages: BillingPages = {
    open: false,
    invoices: [],
    payments: [],
};

export function historyPath(view: BillingPages) {
    const query = new URLSearchParams();
    const invoice = view.invoices.at(-1);
    const payment = view.payments.at(-1);
    if (view.open) query.set("invoice_status", "open");
    if (invoice) query.set("invoice_after", invoice);
    if (payment) query.set("payment_after", payment);
    return "/v1/billing" + (query.size ? "?" + query.toString() : "");
}

export function checkPage(result: Summary, view: BillingPages) {
    if (result.state !== "linked") return;
    if (
        result.invoice_status !== (view.open ? "open" : undefined) ||
        (view.open &&
            result.invoices.some((entry) => entry.status !== "open")) ||
        result.invoice_after !== view.invoices.at(-1) ||
        result.payment_after !== view.payments.at(-1)
    ) {
        throw new Error("Billing history does not match the requested page");
    }
}

export function documentSelection(
    action: { kind: DocumentKind; reference: string },
    view: BillingPages,
) {
    const receipt = action.kind === "receipt";
    const after = (receipt ? view.payments : view.invoices).at(-1);
    return {
        ...action,
        ...(view.open && !receipt ? { invoice_status: "open" } : {}),
        ...(after ? { after } : {}),
    };
}
