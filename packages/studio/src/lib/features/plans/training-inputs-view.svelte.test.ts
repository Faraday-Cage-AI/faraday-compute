import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { openTrainingInputs } from "./open.ts";
import { plan, requested, trainingInputs } from "./testing/fixtures.ts";
import TrainingInputsView from "./training-inputs-view.svelte";
import type { TrainingInputs } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const id = "9a7e000001ab";
const path = `/v1/plans/${id}`;

async function show(inputs: TrainingInputs = trainingInputs()) {
    const h = connectHarness(createHarness());
    h.route = async (url) => {
        if (url === path) return h.response(200, plan());
        if (url === `${path}/training-inputs`) return h.response(200, inputs);
        if (url === `${path}/training-inputs/download`)
            return {
                ...h.response(200, {}),
                blob: async () => new Blob(["zip"]),
            } as unknown as Response;
        return h.normal(url);
    };
    openTrainingInputs(h.studio, { id });
    render(TrainingInputsView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });
    await expect
        .element(
            page.getByRole("heading", { level: 3, name: "Training data only" }),
        )
        .toBeVisible();
    return h;
}

it("walks through downloading, copying and verifying the inputs", async () => {
    const h = await show();

    await expect
        .element(page.getByText("local staging", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("01 · Download")).toBeVisible();
    await expect
        .element(page.getByText(/1,200 examples\s*· customer/))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Development and test examples stay out of this package.",
            ),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByRole("heading", { level: 3, name: "Model hash pinned" }),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByRole("heading", {
                level: 3,
                name: "Check mounted inputs",
            }),
        )
        .toBeVisible();
    await expect
        .element(page.getByText("This plan does not pin a model snapshot."))
        .not.toBeInTheDocument();
    expect(h.studio.detail).toMatchObject({
        title: "Prepare training inputs",
        label: "support-tune",
    });
});

it("lists the volumes and the copy command", async () => {
    await show();

    const cells = (row: number) =>
        page.getByRole("row").nth(row).getByRole("cell");
    await expect
        .element(page.getByRole("row").first())
        .toHaveTextContent(/^Input\s*Volume\s*Path inside the job$/);
    await expect.element(cells(1).nth(0)).toHaveTextContent("base model");
    await expect.element(cells(1).nth(1)).toHaveTextContent("base-model");
    await expect.element(cells(1).nth(2)).toHaveTextContent("/models/base");
    await expect.element(cells(2).nth(0)).toHaveTextContent("dataset");
    await expect.element(page.getByText("Copy and verify")).toBeVisible();
    await expect
        .element(page.getByText(/^faraday train stage train\.sft\.jsonl/))
        .toBeVisible();
    await expect
        .element(page.getByText(/faraday train verify-inputs/))
        .not.toBeVisible();

    await page.getByRole("button", { name: "Recheck without copying" }).click();
    await expect
        .element(
            page.getByText(/^faraday train verify-inputs train\.sft\.jsonl/),
        )
        .toBeVisible();
});

it("downloads the package for the plan", async () => {
    const h = await show();

    await page
        .getByRole("button", { name: "Download training inputs" })
        .click();

    await expect.poll(() => h.downloads.length).toBe(1);
    expect(h.downloads[0].filename).toBe(`${id}-inputs.zip`);
    expect(requested(h, `${path}/training-inputs/download`)).toBe(true);
});

it("asks to pin the model when the plan has no snapshot hash", async () => {
    await show(trainingInputs({ model_sha256: null }));

    await expect
        .element(
            page.getByRole("heading", {
                level: 3,
                name: "Pin your model first",
            }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("note"))
        .toHaveTextContent("This plan does not pin a model snapshot.");
    await expect
        .element(page.getByRole("note"))
        .toHaveTextContent(/faraday train inspect-model \/approved\/model/);
});

it("goes back to the job plan", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Back to job plan" }).click();

    expect(h.studio.detail).toMatchObject({
        key: `plan:${id}`,
        view: "plan",
        title: "support-tune",
    });
});

it("shows why the inputs could not be loaded", async () => {
    const h = connectHarness(createHarness());
    h.route = async (url) =>
        url === `${path}/training-inputs`
            ? h.response(409, { detail: "Only training plans have inputs." })
            : url === path
              ? h.response(200, plan())
              : h.normal(url);
    openTrainingInputs(h.studio, { id });
    render(TrainingInputsView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });

    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Training inputs could not be loaded.");
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Only training plans have inputs.");
});
