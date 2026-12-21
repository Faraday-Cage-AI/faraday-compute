import { expect, it } from "vitest";
import { amount, documentUrl } from "./billing.ts";

it("formats processor minor units for zero, two and three decimal currencies", () => {
    expect(amount(1234, "jpy")).toBe("¥1,234");
    expect(amount(1234, "usd")).toBe("$12.34");
    expect(amount(1000, "kwd")).toMatch(/1\.000$/);
    expect(amount(1100, "BHD")).toMatch(/1\.100$/);
    expect(amount(1000, "isk")).toMatch(/10$/);
    expect(amount(1000, "ugx")).toMatch(/10$/);
});

it("accepts only the expected Stripe host and document type", () => {
    const pdf = "https://pay.stripe.com/invoice/acct_example/test_A-7/pdf?s=ap";
    const receipt = "https://pay.stripe.com/receipts/payment/example";
    expect(documentUrl("invoice", pdf)).toBe(pdf);
    const newer = pdf.replace("pay.stripe.com/invoice", "invoice.stripe.com/i");
    expect(documentUrl("invoice", newer)).toBe(newer);
    expect(documentUrl("receipt", receipt)).toBe(receipt);
    expect(() => documentUrl("invoice", receipt)).toThrow();
    expect(() => documentUrl("receipt", pdf)).toThrow();
    for (const link of [
        pdf.replace("pay.", "billing."),
        pdf.replace(".com/", ".com.evil/"),
        pdf + "#fragment",
        receipt + "\\..",
        receipt.replace("/example", "/../example"),
        receipt.replace("https:", "http:"),
    ]) {
        expect(() => documentUrl("invoice", link)).toThrow();
        expect(() => documentUrl("receipt", link)).toThrow();
    }
});

it("restricts hosted reviews to Stripe test invoices", () => {
    const hosted =
        "https://invoice.stripe.com/i/acct_example/test_current?s=em";
    expect(documentUrl("hosted_invoice", hosted)).toBe(hosted);
    for (const url of [
        hosted.replace("test_", "live_"),
        hosted.replace(".com/", ".com.other/"),
        hosted.replace("/test_", "/../test_"),
        hosted.replace("?", "/pdf?"),
        hosted + "#other",
        hosted + "\n",
        hosted.replace("https:", "http:"),
    ]) {
        expect(() => documentUrl("hosted_invoice", url)).toThrow();
    }
});
