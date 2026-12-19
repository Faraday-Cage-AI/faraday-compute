import type { Studio } from "#lib/state/studio.svelte.ts";
import {
    managedActive,
    upsertManagedRun,
    validateManagedRun,
} from "#lib/features/training/managed.ts";
import {
    canWatchModels,
    modelSessionDelay,
    modelSessionRetryDelay,
    refreshModelInventory,
} from "./inventory.ts";

export const exportPoll = "models.training";

/** Watch only runs started here. Never resubmit training while checking its result. */
export function watchExports(studio: Studio) {
    const inventory = studio.modelInventory;
    const epoch = studio.epoch;
    const current = () =>
        studio.epoch === epoch &&
        inventory === studio.modelInventory &&
        canWatchModels(studio);
    studio.polls.stop(exportPoll);
    if (!current() || !inventory.awaiting.length) return;
    let index = 0;
    studio.polls.start(exportPoll, {
        scope: "page",
        delay: 250,
        run: async (tick) => {
            if (!current() || !inventory.awaiting.length) return null;
            const id = inventory.awaiting[index++ % inventory.awaiting.length];
            try {
                const run = validateManagedRun(
                    await studio.api(
                        "/v1/managed-runs/" + encodeURIComponent(id),
                    ),
                );
                if (!tick.active || !current()) return null;
                if (
                    run.id !== id ||
                    !run.request.weights_from ||
                    run.serving_from
                )
                    throw new Error("Unexpected training result");
                if (!upsertManagedRun(studio.managed, run))
                    return modelSessionDelay;
                inventory.trainingError = false;
                if (!managedActive(run) && !inventory.loading) {
                    // A failed or superseded list read must not lose the export.
                    const refreshed = await refreshModelInventory(studio);
                    if (!tick.active || !current()) return null;
                    if (!refreshed) return modelSessionRetryDelay;
                    inventory.awaiting = inventory.awaiting.filter(
                        (saved) => saved !== id,
                    );
                    if (
                        run.phase === "failed" ||
                        run.phase === "evaluation_failed"
                    ) {
                        studio.notify(
                            "Training ended without a passing model. Check the run in Training.",
                            true,
                        );
                    }
                }
            } catch {
                if (!tick.active || !current()) return null;
                inventory.trainingError = true;
                return modelSessionRetryDelay;
            }
            return current() && inventory.awaiting.length
                ? modelSessionDelay
                : null;
        },
    });
}
