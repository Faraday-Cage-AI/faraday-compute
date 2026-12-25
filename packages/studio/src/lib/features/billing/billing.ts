export interface Contact {
    admins: Record<string, string>;
    member: string | null;
    revision: number;
}

export type DocumentKind = "invoice" | "receipt" | "hosted_invoice";
interface RecordBase {
    document?: string;
    created: number;
    status: string;
    currency: string;
}
interface Invoice extends RecordBase {
    review?: string;
    due_date?: number;
    next_payment_attempt?: number;
    number: string | null;
    total: number;
    amount_remaining: number;
}
const refundLabels = {
    requires_action: "refund needs action",
    pending: "refund pending",
    failed: "refund failed",
    canceled: "refund canceled",
};
interface Payment extends RecordBase {
    declined?: boolean;
    amount_capturable: number;
    amount_received: number;
    amount_refunded: number | null;
    refund_activity?: Partial<Record<keyof typeof refundLabels, number>>;
}

export type Summary =
    | { state: "disabled" }
    | { state: "unlinked" }
    | {
          state: "linked";
          event_revision?: number;
          has_payment_method: boolean;
          has_contact: boolean;
          credits: Record<string, number>;
          next_invoice_debits?: Record<string, number>;
          invoices: Invoice[];
          invoice_status?: "open";
          more_invoices: boolean;
          payments: Payment[];
          more_payments: boolean;
          invoice_after?: string;
          payment_after?: string;
          next_invoice_after?: string;
          next_payment_after?: string;
      };

// Stripe amounts are in minor units, including hundredths for ISK and UGX.
const zeroDecimals = new Set(
    "bif clp djf gnf jpy kmf krw mga pyg rwf vnd vuv xaf xof xpf".split(" "),
);
export function amount(value: number, currency: string) {
    const code = currency.toLowerCase();
    const formatter = new Intl.NumberFormat("en-US", {
        style: "currency",
        currency: code,
        ...(zeroDecimals.has(code)
            ? { minimumFractionDigits: 0, maximumFractionDigits: 0 }
            : {}),
    });
    const digits =
        code === "isk" || code === "ugx"
            ? 2
            : (formatter.resolvedOptions().maximumFractionDigits ?? 2);
    return formatter.format(value / 10 ** digits);
}

export function refundLines(payment: Payment) {
    if (payment.amount_refunded === null) return ["Refund total unavailable"];
    const lines = payment.amount_refunded
        ? [amount(payment.amount_refunded, payment.currency) + " refunded"]
        : [];
    for (const status of Object.keys(
        refundLabels,
    ) as (keyof typeof refundLabels)[]) {
        const value = payment.refund_activity?.[status];
        if (value)
            lines.push(
                amount(value, payment.currency) + " " + refundLabels[status],
            );
    }
    return lines;
}

export function paymentLabel(payment: Payment) {
    if (payment.amount_refunded)
        return payment.amount_refunded === payment.amount_received
            ? "Refunded"
            : "Partly refunded";
    switch (payment.status) {
        case "requires_payment_method":
            return payment.declined ? "Card declined" : "Payment method needed";
        case "requires_capture":
            return "Authorized";
        case "requires_confirmation":
            return "Awaiting confirmation";
        case "requires_action":
            return "Action needed";
        case "succeeded":
            return "Paid";
        case "canceled":
            return "Canceled";
        default:
            return "Pending";
    }
}

export function date(seconds: number) {
    return new Date(seconds * 1000).toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
        year: "numeric",
    });
}

export function portalUrl(value: string) {
    if (!/^https:\/\/billing\.stripe\.com\/p\/session[/?][!-~]+$/.test(value))
        throw new Error("Invalid billing link");
    return value;
}

const documents = {
    hosted_invoice:
        /^https:\/\/invoice\.stripe\.com\/i\/acct_[a-zA-Z0-9]+\/test_[a-zA-Z0-9_=-]+(?:\?[a-zA-Z0-9_=&%-]+)?$/,
    invoice:
        /^https:\/\/(?:pay\.stripe\.com\/invoice|invoice\.stripe\.com\/i)\/[a-zA-Z0-9_-]+\/[a-zA-Z0-9_=-]+\/pdf(?:\?[a-zA-Z0-9_=&%-]+)?$/,
    receipt:
        /^https:\/\/pay\.stripe\.com\/receipts\/(?:payment\/)?[a-zA-Z0-9_=-]+(?:\?[a-zA-Z0-9_=&%-]+)?$/,
};
export function documentUrl(kind: DocumentKind, value: string) {
    if (!documents[kind].test(value))
        throw new Error("Invalid billing document");
    return value;
}
