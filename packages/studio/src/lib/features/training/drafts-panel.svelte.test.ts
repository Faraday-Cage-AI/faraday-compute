import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import DraftsPanel from "./drafts-panel.svelte";
import { draftId, savedDraft } from "./testing/draft-fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

function listed(overrides: Parameters<typeof savedDraft>[0] = {}) {
    const { source: _source, ...item } = savedDraft(overrides);
    void _source;
    return item;
}

it("lists drafts with their method, model and next step and opens one to resume", async () => {
    const h = connectHarness(createHarness());
    h.studio.trainingDrafts = {
        items: [
            listed({ missing: ["Choose reviewed data"] }),
            listed({
                id: "2ea4d4af-7001-4c3e-9d6b-0d5f3a2b9c11",
                spec: { name: "prefs", method: "dpo", model_choice: null },
            }),
        ],
        errors: [{ id: "x" }],
        truncated: true,
    };
    await render(DraftsPanel, { context: studioContext(h.studio) });
    await expect
        .element(page.getByText(/failed integrity checks/))
        .toBeVisible();
    await expect.element(page.getByText(/latest 200 drafts/)).toBeVisible();
    await expect.element(page.getByText("Choose reviewed data")).toBeVisible();
    await expect.element(page.getByText("Preferences")).toBeVisible();
    await expect
        .element(page.getByText("Model can be chosen later"))
        .toBeVisible();
    await expect.element(page.getByText("Set up compute")).toBeVisible();
    h.studio.managed.catalog = { models: [], available: true };
    await expect.element(page.getByText("Review training setup")).toBeVisible();

    await page.getByRole("button", { name: "Resume support-learning" }).click();
    expect(h.studio.detail).toMatchObject({
        key: `learning-draft:${draftId}`,
        title: "support-learning",
        view: "learning-draft",
    });

    h.studio.filter = "dpo";
    await expect
        .element(
            page.getByRole("button", {
                name: "support-learning",
                exact: true,
            }),
        )
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "prefs", exact: true }))
        .toBeVisible();
    h.studio.filter = "nothing";
    await expect.element(page.getByText("No matching drafts")).toBeVisible();
});

it("offers a new learning draft when there are none", async () => {
    const h = connectHarness(createHarness());
    h.route = async (url) =>
        url === "/v1/managed-runs/catalog"
            ? h.response(200, { models: [], available: false })
            : h.normal(url);
    const context = studioContext(h.studio);
    await render(DraftsPanel, { context });
    await render(FormHost, { context });
    await expect
        .element(page.getByText("No learning drafts yet"))
        .toBeVisible();
    await page.getByRole("button", { name: "New learning draft" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "New learning draft" }))
        .toBeVisible();
});
