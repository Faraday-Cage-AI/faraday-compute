import { expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { submitManagedRun } from "./managed.ts";
import PendingSubmission from "./pending-submission.svelte";
import { runId } from "./testing/fixtures.ts";

it("keeps the receipt visible and re-enables actions without resending", async () => {
    const h = connectHarness(createHarness());
    h.route = () => h.response(502, {}, false, { "Retry-After": "60" });
    await submitManagedRun(h.studio, { id: runId });
    const screen = await render(PendingSubmission, {
        context: studioContext(h.studio),
    });
    const retry = screen.getByRole("button", { name: "Retry same request" });
    const check = screen.getByRole("button", { name: "Check status" });
    await expect.element(screen.getByText(runId)).toBeVisible();
    await expect.element(retry).toBeDisabled();
    await expect.element(check).toBeDisabled();
    await expect
        .element(screen.getByRole("button", { name: "Copy run ID" }))
        .toBeEnabled();
    expect(h.timers.size).toBe(1);
    const [[id, timer]] = h.timers;
    expect(timer.delay).toBeGreaterThan(30000);
    h.timers.delete(id);
    await timer.fn();
    await expect.element(retry).toBeEnabled();
    await expect.element(check).toBeEnabled();
    expect(h.calls).toHaveLength(1);
});
