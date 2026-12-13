import { describe, expect, it } from "vitest";
import {
    budgetMoney,
    date,
    filtered,
    json,
    labelStatus,
    locationLabel,
    short,
    statusTone,
    timestamp,
} from "#lib/format/index.ts";

describe("json", () => {
    it("pretty-prints with two spaces", () => {
        expect(json({ a: [1] })).toBe('{\n  "a": [\n    1\n  ]\n}');
        expect(json("x")).toBe('"x"');
        expect(json(null)).toBe("null");
    });

    it("is empty for undefined", () => {
        expect(json(undefined)).toBe("");
    });
});

describe("short", () => {
    it("keeps ten characters", () => {
        expect(short("0123456789abcdef")).toBe("0123456789");
        expect(short("abc")).toBe("abc");
        expect(short(12345678901234)).toBe("1234567890");
    });

    it("is empty for missing values", () => {
        expect(short(undefined)).toBe("");
        expect(short(null)).toBe("");
        expect(short("")).toBe("");
    });
});

describe("locationLabel", () => {
    it("numbers list positions from one and spaces out names", () => {
        expect(locationLabel(["body", "spec", 0, "max_steps"])).toBe(
            "body → spec → 1 → max steps",
        );
        expect(locationLabel(["", null])).toBe("Unknown → Unknown");
    });

    it("names an empty or malformed location Configuration", () => {
        expect(locationLabel([])).toBe("Configuration");
        expect(locationLabel(undefined)).toBe("Configuration");
        expect(locationLabel("body")).toBe("Configuration");
    });
});

describe("labelStatus", () => {
    it("replaces every underscore", () => {
        expect(labelStatus("delete_failed_now")).toBe("delete failed now");
        expect(labelStatus("ready")).toBe("ready");
    });

    it("defaults to Unknown", () => {
        expect(labelStatus(undefined)).toBe("Unknown");
        expect(labelStatus("")).toBe("Unknown");
        expect(labelStatus(null)).toBe("Unknown");
    });
});

describe("statusTone", () => {
    it.each(["approved", "ready", "active", "passed", "Connected"])(
        "%s is good",
        (s) => expect(statusTone(s)).toBe("good"),
    );
    it.each(["failed", "rejected", "delete_failed", "blocked"])(
        "%s is bad",
        (s) => expect(statusTone(s)).toBe("bad"),
    );
    it.each(["pending", "applying", "submitted", "deleting"])(
        "%s is a warning",
        (s) => expect(statusTone(s)).toBe("warn"),
    );

    it("marks synthetic data purple", () => {
        expect(statusTone("synthetic")).toBe("purple");
    });

    it("is plain for anything else, matching case", () => {
        expect(statusTone("connected")).toBe("");
        expect(statusTone("Ready")).toBe("");
        expect(statusTone("draft")).toBe("");
        expect(statusTone(undefined)).toBe("");
    });
});

describe("date", () => {
    it("shows month and day", () => {
        const value = "2024-03-05T12:00:00Z";
        expect(date(value)).toBe(
            new Date(value).toLocaleDateString(undefined, {
                month: "short",
                day: "numeric",
            }),
        );
        const ms = Date.UTC(2023, 0, 9, 12);
        expect(date(ms)).toBe(
            new Date(ms).toLocaleDateString(undefined, {
                month: "short",
                day: "numeric",
            }),
        );
    });

    it("shows a dash for missing or invalid values", () => {
        expect(date(undefined)).toBe("—");
        expect(date(null)).toBe("—");
        expect(date("")).toBe("—");
        expect(date(0)).toBe("—");
        expect(date("not a date")).toBe("—");
    });
});

describe("timestamp", () => {
    it("shows the local date and time", () => {
        const value = "2024-03-05T12:34:56Z";
        expect(timestamp(value)).toBe(new Date(value).toLocaleString());
        const d = new Date(Date.UTC(2022, 6, 1));
        expect(timestamp(d)).toBe(d.toLocaleString());
    });

    it("shows a dash for missing or invalid values", () => {
        expect(timestamp(undefined)).toBe("—");
        expect(timestamp(null)).toBe("—");
        expect(timestamp("")).toBe("—");
        expect(timestamp("not a date")).toBe("—");
    });
});

describe("filtered", () => {
    const items = [{ name: "Alpha" }, { name: "beta" }, { name: "Gamma" }];
    const name = (item: { name: string }) => item.name;

    it("matches a substring ignoring case", () => {
        expect(filtered(items, name, "A")).toEqual(items);
        expect(filtered(items, name, "ALP")).toEqual([{ name: "Alpha" }]);
        expect(filtered(items, name, "mm")).toEqual([{ name: "Gamma" }]);
    });

    it("keeps everything for an empty filter and nothing for no match", () => {
        expect(filtered(items, name, "")).toEqual(items);
        expect(filtered(items, name, "zeta")).toEqual([]);
    });
});

it("formats budget amounts in dollars with up to six decimals", () => {
    expect(budgetMoney(null)).toBe("Unknown");
    expect(budgetMoney(undefined)).toBe("Unknown");
    expect(budgetMoney(12)).toBe("$12.00");
    expect(budgetMoney("0.0000125")).toBe("$0.000013");
    expect(budgetMoney(1234.5)).toBe("$1,234.50");
});
