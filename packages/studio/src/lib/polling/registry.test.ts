import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PollRegistry, type PollTick } from "./registry.ts";

beforeEach(() => {
    vi.useFakeTimers();
});

afterEach(() => {
    vi.useRealTimers();
});

describe("PollRegistry", () => {
    it("runs after the first delay, then after each returned delay, until a step returns null", async () => {
        const polls = new PollRegistry();
        const runs: number[] = [];
        const delays = [2500, 3000, null];
        polls.start("managed", {
            scope: "page",
            delay: 1000,
            run: () => {
                runs.push(Date.now());
                return delays.shift() ?? null;
            },
        });
        const start = Date.now();

        await vi.advanceTimersByTimeAsync(999);
        expect(runs).toEqual([]);
        await vi.advanceTimersByTimeAsync(1);
        await vi.advanceTimersByTimeAsync(2500);
        await vi.advanceTimersByTimeAsync(3000);
        expect(runs.map((at) => at - start)).toEqual([1000, 3500, 6500]);
        expect(polls.has("managed")).toBe(false);
        expect(vi.getTimerCount()).toBe(0);
    });

    it("cancels an immediate read and discards its delay on replacement", async () => {
        const polls = new PollRegistry();
        const first = vi.fn(async (tick: PollTick) => {
            await Promise.resolve();
            expect(tick.signal.aborted).toBe(true);
            return 1000;
        });
        polls.start("training", {
            scope: "detail",
            delay: "immediate",
            run: first,
        });
        expect(first).toHaveBeenCalledOnce();
        const next = vi.fn(() => null);
        polls.start("training", { scope: "page", delay: 2000, run: next });
        await vi.advanceTimersByTimeAsync(3000);
        expect(first).toHaveBeenCalledOnce();
        expect(next).toHaveBeenCalledOnce();
        expect(vi.getTimerCount()).toBe(0);
    });

    it("replaces a poll that uses the same key", async () => {
        const polls = new PollRegistry();
        const old = vi.fn(() => 10);
        const current = vi.fn(() => null);
        polls.start("traces.watch", { scope: "page", delay: 10, run: old });
        polls.start("traces.watch", { scope: "page", delay: 20, run: current });

        await vi.advanceTimersByTimeAsync(50);
        expect(old).not.toHaveBeenCalled();
        expect(current).toHaveBeenCalledOnce();
    });

    it("stops only the scopes it is asked to, and stopAll stops everything", async () => {
        const polls = new PollRegistry();
        const run = () => 1000;
        polls.start("environment.report", {
            scope: "detail",
            delay: 1000,
            run,
        });
        polls.start("managed.runs", { scope: "page", delay: 1000, run });
        polls.start("traces.watch", { scope: "connection", delay: 1000, run });

        polls.stopScope("detail");
        expect(
            ["environment.report", "managed.runs", "traces.watch"].map((key) =>
                polls.has(key),
            ),
        ).toEqual([false, true, true]);
        polls.stopScope("page", "detail");
        expect(polls.has("managed.runs")).toBe(false);
        polls.stopAll();
        expect(polls.has("traces.watch")).toBe(false);
        expect(vi.getTimerCount()).toBe(0);
    });

    it("discards the result of a step that was in flight when the poll stopped", async () => {
        const polls = new PollRegistry();
        let finish!: (delay: number) => void;
        let seen: PollTick | undefined;
        polls.start("inference.recovery", {
            scope: "detail",
            delay: 0,
            run: (tick) => {
                seen = tick;
                return new Promise<number>((resolve) => (finish = resolve));
            },
        });
        await vi.advanceTimersByTimeAsync(0);
        expect(seen?.active).toBe(true);

        polls.stop("inference.recovery");
        expect(seen?.active).toBe(false);
        expect(seen?.signal.aborted).toBe(true);
        finish(1000);
        await vi.advanceTimersByTimeAsync(5000);
        expect(vi.getTimerCount()).toBe(0);
    });

    it("stops a poll whose step throws and reports the error", async () => {
        const failures: [string, unknown][] = [];
        const polls = new PollRegistry({
            onError: (error, key) => failures.push([key, error]),
        });
        polls.start("broken", {
            scope: "page",
            delay: 0,
            run: () => {
                throw new Error("feature bug");
            },
        });
        await vi.advanceTimersByTimeAsync(0);

        expect(polls.has("broken")).toBe(false);
        expect(failures).toEqual([["broken", new Error("feature bug")]]);
        expect(vi.getTimerCount()).toBe(0);
    });

    it("accepts injected timers", () => {
        const scheduled: { callback: () => void; ms: number }[] = [];
        const polls = new PollRegistry({
            timers: {
                setTimeout: (callback, ms) => scheduled.push({ callback, ms }),
                clearTimeout: () => {},
            },
        });
        polls.start("example", { scope: "page", delay: 2000, run: () => null });
        expect(scheduled.map(({ ms }) => ms)).toEqual([2000]);
    });
});
