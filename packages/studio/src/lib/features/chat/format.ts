import type { ChatReceipt } from "./types.ts";

export function usd(value: string | number): string {
    return `$${Number(value).toLocaleString("en-US", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 6,
    })}`;
}

export function accessEnds(expiresAt: string): string {
    return `Access ends ${new Date(expiresAt).toLocaleString()}`;
}

export function receiptLabel(receipt: ChatReceipt): string {
    return receipt.elapsed_ms == null
        ? "Receipt"
        : String(receipt.elapsed_ms) + " ms · Receipt";
}
