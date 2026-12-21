import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";
import DevelopmentChecks from "./development-checks.svelte";
import type { SamplePlan } from "./samples.ts";

const id = "4".repeat(32);
const url = "/v1/managed-runs/" + id + "/samples";
const plan: SamplePlan = {
    split: "dev",
    intermediate: true,
    separate_worker: false,
    delivery: "after_training",
    dev_sha256: "d".repeat(64),
    every_steps: 10,
    steps: [10, 20],
    prompts: 2,
    max_new_tokens: 12,
    max_output_tokens: 48,
};
const history = (text = false) => ({
    run_id: id,
    plan,
    state: "complete",
    prompts: text ? ["First prompt", "Second prompt"] : undefined,
    rounds: plan.steps.map((step) => ({
        step,
        answers: [1, 2].map((i) => ({
            matched: i === 2 && step === 20,
            tokens: step === 10 ? 12 : 2,
            at_limit: step === 10,
            text: text ? "Answer " + i + " at " + step : undefined,
        })),
    })),
});
afterEach(() => vi.unstubAllGlobals());

async function host(role: "admin" | "operator") {
    const h = connectHarness(createHarness(), { workspace_role: role });
    h.route = async (path) =>
        h.response(200, history(path.endsWith("?include_text=true")));
    await render(DevelopmentChecks, {
        props: { id, plan, current: () => true, stopped: false },
        context: studioContext(h.studio),
    });
    return h;
}
const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
const reveal = "Show prompts and answers";

it("shows each prompt at the same intermediate steps and hides private text on disconnect", async () => {
    const h = await host("admin");
    expect(h.calls).toHaveLength(0);
    await button("View results").click();
    await expect
        .element(page.getByText("Step 20", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText(/Token limit/)).toBeVisible();
    await button("Prompt 2").click();
    await expect.element(page.getByText(/Matched/)).toBeVisible();
    expect(h.calls.map((c) => c.path)).toEqual([url]);
    await button(reveal).click();
    await expect.element(page.getByText("Second prompt")).toBeVisible();
    await expect.element(page.getByText("Answer 2 at 10")).toBeVisible();
    await expect.element(page.getByText("Answer 2 at 20")).toBeVisible();
    await expect
        .element(page.getByText("First prompt"))
        .not.toBeInTheDocument();
    expect(h.calls.at(-1)?.path).toBe(url + "?include_text=true");
    window.dispatchEvent(new Event("offline"));
    await expect.element(button("View results")).toBeVisible();
    await expect
        .element(page.getByText("Second prompt"))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText("Answer 2 at 10"))
        .not.toBeInTheDocument();
});

it("keeps unrequested text out of the panel and lets members retry a failed read", async () => {
    const h = await host("operator");
    h.route = async () => h.response(200, history(true));
    await button("View results").click();
    await expect.element(page.getByRole("alert")).toBeVisible();
    await expect
        .element(page.getByText("First prompt"))
        .not.toBeInTheDocument();
    h.route = async () => h.response(503, {});
    await button("Try again").click();
    await expect.element(button("Try again")).toBeVisible();
    h.route = async () => h.response(200, history());
    await button("Try again").click();
    await expect.element(button("Refresh")).toBeVisible();
    await expect.element(button(reveal)).not.toBeInTheDocument();
    expect(h.calls.map((c) => c.path)).toEqual([url, url, url]);
});

it("discards a late response after loss of admin access and allows another read", async () => {
    const h = await host("admin");
    await button("View results").click();
    const waiting = deferred<Response>();
    h.route = async () => waiting.wait();
    await button(reveal).click();
    await expect.poll(() => waiting.requested).toBe(true);
    h.studio.workspace!.workspace_role = "operator";
    await expect.element(button("View results")).toBeVisible();
    waiting.resolve(h.response(200, history(true)));
    h.route = async () => h.response(200, history());
    await button("View results").click();
    await expect.element(button("Refresh")).toBeVisible();
    await expect
        .element(page.getByText("First prompt"))
        .not.toBeInTheDocument();
    await expect.element(button(reveal)).not.toBeInTheDocument();
});
