import { expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";
import AttachDataset from "./attach-dataset.svelte";
import { savedDraft } from "./testing/draft-fixtures.ts";

it.each(["viewer", "workspace", "page"])(
    "ignores a draft read that resolves after a change of %s",
    async (change) => {
        const d = savedDraft({
            spec: { name: "support", method: "sft", source: null },
            source: null,
        });
        const h = connectHarness(createHarness(), {
            artifacts: [
                {
                    kind: "datasets",
                    id: "approved",
                    files: { "train.sft.jsonl": "sha" },
                },
            ],
            workspace_role: "operator",
        });
        const pending = deferred<Response>();
        h.route = async (url) =>
            url === "/v1/training-drafts/" + d.id
                ? pending.wait()
                : h.normal(url);
        const onopen = vi.fn();
        render(AttachDataset, {
            props: {
                datasetId: "approved",
                target: { ...d, name: d.spec.name, method: d.spec.method },
                onopen,
            },
            context: studioContext(h.studio),
        });
        const review = page.getByRole("button", { name: "Review draft" });
        await review.click();
        await vi.waitFor(() => expect(pending.requested).toBe(true));
        if (change === "viewer") h.studio.workspace!.workspace_role = "viewer";
        else if (change === "workspace") {
            h.studio.disconnect(false);
            connectHarness(h, { tenant: "another" });
        } else h.studio.nextViewGeneration();
        pending.resolve(h.response(200, d));
        if (change === "page") await expect.element(review).toBeEnabled();
        else await expect.element(review).not.toBeInTheDocument();
        expect(h.studio.form).toBeNull();
        expect(onopen).not.toHaveBeenCalled();
    },
);

it("explains a partial list even when none of the recent drafts match", async () => {
    const h = connectHarness(createHarness(), {
        artifacts: [
            {
                kind: "datasets",
                id: "approved",
                files: { "train.sft.jsonl": "sha" },
            },
        ],
        workspace_role: "operator",
    });
    h.studio.trainingDrafts.truncated = true;
    render(AttachDataset, {
        props: { datasetId: "approved" },
        context: studioContext(h.studio),
    });
    await expect.element(page.getByText(/latest 200 drafts/)).toBeVisible();
    await expect
        .element(page.getByLabelText("Use a saved draft"))
        .not.toBeInTheDocument();
    h.studio.trainingDrafts.truncated = false;
    await expect
        .element(page.getByText(/latest 200 drafts/))
        .not.toBeInTheDocument();
});
