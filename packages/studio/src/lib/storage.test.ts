import { afterEach, describe, expect, it, vi } from "vitest";
import {
    lastSignInHandoff,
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
