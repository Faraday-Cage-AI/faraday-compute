import { afterEach, describe, expect, it, vi } from "vitest";
import {
    lastSignInHandoff,
    defaultModelColumns,
    modelColumns,
    rememberModelColumns,
    recordSignInHandoff,
    rememberSidebarCompact,
    sidebarCompact,
} from "./storage.ts";

function memoryStorage() {
    const values = new Map<string, string>();
    return {
        values,
        getItem: (key: string) => values.get(key) ?? null,
        setItem: (key: string, value: string) => void values.set(key, value),
    };
}

const blocked = {
    getItem: () => {
        throw new Error("storage disabled");
    },
    setItem: () => {
        throw new Error("storage disabled");
    },
};

afterEach(() => {
    vi.unstubAllGlobals();
});

describe("sign-in handoff timestamp", () => {
    it("is 0 until recorded and stores only the time", () => {
        const storage = memoryStorage();
        vi.stubGlobal("sessionStorage", storage);

        expect(lastSignInHandoff()).toBe(0);
        recordSignInHandoff(1_700_000_000_000);
        expect(lastSignInHandoff()).toBe(1_700_000_000_000);
        expect([...storage.values]).toEqual([
            ["faraday.studio.signin-at", "1700000000000"],
        ]);
    });

    it("treats an unreadable value as no handoff", () => {
        const storage = memoryStorage();
        storage.values.set("faraday.studio.signin-at", "not a time");
        vi.stubGlobal("sessionStorage", storage);

        expect(lastSignInHandoff()).toBe(0);
    });

    it("throws when storage is blocked, so callers can avoid a redirect loop", () => {
        vi.stubGlobal("sessionStorage", blocked);

        expect(() => lastSignInHandoff()).toThrow("storage disabled");
        expect(() => recordSignInHandoff(1)).toThrow("storage disabled");
    });
});

describe("collapsed sidebar", () => {
    it("round-trips through localStorage", () => {
        const storage = memoryStorage();
        vi.stubGlobal("localStorage", storage);

        expect(sidebarCompact()).toBe(false);
        rememberSidebarCompact(true);
        expect(sidebarCompact()).toBe(true);
        expect(storage.values.get("faraday.sidebar.compact")).toBe("true");
        rememberSidebarCompact(false);
        expect(sidebarCompact()).toBe(false);
    });

    it("falls back to expanded when storage is blocked", () => {
        vi.stubGlobal("localStorage", blocked);

        expect(sidebarCompact()).toBe(false);
        expect(() => rememberSidebarCompact(true)).not.toThrow();
    });
});

describe("saved model columns", () => {
    it("remembers visible fields per tab and opaque workspace, including an empty selection", () => {
        const storage = memoryStorage();
        vi.stubGlobal("sessionStorage", storage);
        const second = "ws-0123456789abcdef";
        rememberModelColumns("home", ["Project", "Run ID", "Run ID"]);
        rememberModelColumns(second, []);
        expect(modelColumns("home")).toEqual(["Run ID", "Project"]);
        expect(modelColumns(second)).toEqual([]);
        rememberModelColumns("raw-project", ["Updated"]);
        expect(modelColumns("raw-project")).toEqual(defaultModelColumns);
        expect(storage.values.size).toBe(2);
    });
    it("ignores broken and unrecognized settings without displaying stored text", () => {
        const storage = memoryStorage();
        vi.stubGlobal("sessionStorage", storage);
        rememberModelColumns("home", ["Project"]);
        const [key] = storage.values.keys();
        for (const invalid of [
            "[",
            "null",
            "{}",
            '["Project","Project"]',
            '["Project","unsafe"]',
            "x".repeat(300),
        ]) {
            storage.setItem(key, invalid);
            expect(modelColumns("home")).toEqual(defaultModelColumns);
        }
    });
    it("works without session storage", () => {
        vi.stubGlobal("sessionStorage", blocked);
        rememberModelColumns("home", ["Method"]);
        expect(modelColumns("home")).toEqual(defaultModelColumns);
    });
});
