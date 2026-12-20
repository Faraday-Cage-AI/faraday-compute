import type { PollTick } from "#lib/polling/registry.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";

// Only poll while visible. Abort before replacing an in-flight read. A tab
// returning to the foreground gets a new balance without waiting for the timer.
export function watchBudget(
    studio: Studio,
    key: "budget.notice" | "budget.summary" | "budget.email",
    run: (tick: PollTick) => Promise<void>,
) {
    const interval = 30_000;
    function schedule(delay: number) {
        if (document.hidden) {
            studio.polls.stop(key);
            return;
        }
        studio.polls.start(key, {
            scope: "connection",
            delay,
            async run(tick) {
                if (document.hidden || !studio.connected) return null;
                await run(tick);
                return interval;
            },
        });
    }
    const resume = () => schedule(0);
    schedule(interval);
    document.addEventListener("visibilitychange", resume);
    return () => {
        document.removeEventListener("visibilitychange", resume);
        studio.polls.stop(key);
    };
}
