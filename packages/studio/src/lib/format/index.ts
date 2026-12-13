export type DateInput = string | number | Date | null | undefined;
export type StatusTone = "good" | "bad" | "warn" | "purple" | "";

/** Pretty-printed JSON. Empty for values JSON cannot represent, such as undefined. */
export function json(value: unknown): string {
    return JSON.stringify(value, null, 2) ?? "";
}

/** The first ten characters, enough to tell identifiers apart. */
export function short(value: unknown): string {
    return String(value || "").slice(0, 10);
}

export function labelStatus(status: unknown): string {
    return String(status || "Unknown").replaceAll("_", " ");
}

/** A readable validation location, such as "body → spec → 1 → max steps". */
export function locationLabel(location: unknown): string {
    return Array.isArray(location) && location.length
        ? location
              .map((part) =>
                  typeof part === "number" ? part + 1 : labelStatus(part),
              )
              .join(" → ")
        : "Configuration";
}
const good = ["approved", "ready", "active", "passed", "Connected"];
const bad = ["failed", "rejected", "delete_failed", "blocked"];
const warn = ["pending", "applying", "submitted", "deleting"];

/** The badge tone for a status value. Matching is case-sensitive. */
export function statusTone(value: unknown): StatusTone {
    const s = String(value || "unknown");
    if (good.includes(s)) return "good";
    if (bad.includes(s)) return "bad";
    if (warn.includes(s)) return "warn";
    return s === "synthetic" ? "purple" : "";
}

function parsed(value: DateInput): Date | null {
    if (!value) return null;
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
}

/** Month and day in the browser's locale, or "—". */
export function date(value: DateInput): string {
    return (
        parsed(value)?.toLocaleDateString(undefined, {
            month: "short",
            day: "numeric",
        }) ?? "—"
    );
}

/** Date and time in the browser's locale, or "—". */
export function timestamp(value: DateInput): string {
    return parsed(value)?.toLocaleString() ?? "—";
}

/** Items whose text contains the filter, ignoring case. */
export function filtered<T>(
    items: readonly T[],
    text: (item: T) => string,
    filter: string,
): T[] {
    const needle = filter.toLowerCase();
    return items.filter((item) => text(item).toLowerCase().includes(needle));
}

/** A US dollar amount with 2 to 6 decimals, or "Unknown" when there is none. */
export function budgetMoney(value: unknown): string {
    if (value == null) return "Unknown";
    return new Intl.NumberFormat("en-US", {
        style: "currency",
        currency: "USD",
        minimumFractionDigits: 2,
        maximumFractionDigits: 6,
    }).format(Number(value));
}
