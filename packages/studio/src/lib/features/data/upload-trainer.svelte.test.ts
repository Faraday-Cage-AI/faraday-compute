import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import {
    sagemakerCatalog,
    managedRun,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import UploadTrainer from "./upload-trainer.svelte";
import { practiceOrders } from "./upload.ts";

afterEach(() => vi.unstubAllGlobals());

function show(synthetic = false, compact = false) {
    const h = connectHarness(createHarness());
    const close = vi.fn();
    const catalog = sagemakerCatalog({
        project: "orders",
        synthetic_only: synthetic,
        short_answers: compact,
        training_options: [
            {
                method: "sft",
                models: compact ? ["qwen", "qwen3-06b"] : ["qwen"],
            },
        ],
    });
    h.studio.managed.catalog = catalog;
    vi.spyOn(h.studio, "refresh").mockResolvedValue(undefined);
    const detail = vi
        .spyOn(h.studio, "openDetail")
        .mockImplementation(() => {});
    const dataset = {
        id: "d".repeat(64),
        project: "orders",
        kind: "datasets",
        evidence_kind: synthetic ? "synthetic" : "customer",
        name: "company-examples",
        counts: { train: 37, dev: 10, test: 12 },
    };
    h.route = async (url, options) => {
        if (url === "/v1/data/reviewed-uploads")
            return h.response(201, { dataset });
        if (url === "/v1/managed-runs/prepare") {
            const { id, model, short_answers } = JSON.parse(
                String(options.body),
            );
            return h.response(200, {
                request: {
                    id,
                    model,
                    source: { kind: "datasets", id: dataset.id },
                    recipe: {
                        method: "sft",
                        max_steps: short_answers ? 64 : 210,
                        max_length: short_answers ? 512 : 2048,
                    },
                    evaluation: {
                        min_score: short_answers ? 1 : 0.9,
                        max_tokens: short_answers ? 32 : 256,
                        metric: "exact_match",
                        max_samples: 100,
                    },
                    serving_seconds: 900,
                    serving_requests: 32,
                },
                reserved: false,
                data_origin: dataset.evidence_kind,
                compute_hold_usd: "2.37",
                inference_hold_usd: "0.32",
                idle_seconds: 300,
            });
        }
        if (url === "/v1/managed-runs" && options.method === "POST")
            return h.response(201, {
                ...managedRun("queued"),
                id: JSON.parse(String(options.body)).id.replaceAll("-", ""),
            });
        return h.normal(url);
    };
    render(UploadTrainer, {
        props: { close },
        context: studioContext(h.studio),
    });
    return { h, detail, close };
}
const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
const pick = () =>
    page
        .getByLabelText(/CSV, TSV/)
        .upload(new File([practiceOrders()], "private-account.csv"));

it("projects only approved examples and asks separately before paying for AWS", async () => {
    const { h, detail, close } = show();
    await pick();
    await expect.element(page.getByText("60 ready")).toBeVisible();
    await page.getByText("Why rows were excluded").click();
    await expect.element(page.getByText(/Duplicate question/)).toBeVisible();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    const consent = page.getByRole("checkbox");
    await consent.click();
    await button("Exclude row 2").click();
    await expect.element(consent).not.toBeChecked();
    await expect.element(button("Save dataset and review cost")).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
    await consent.click();
    await button("Save dataset and review cost").click();
    await expect.element(button("Start training on AWS")).toBeEnabled();
    const posts = writesOf(h.calls);
    expect(posts.map((p) => p.path)).toEqual([
        "/v1/data/reviewed-uploads",
        "/v1/managed-runs/prepare",
    ]);
    const data = String(posts[0].options.body);
    expect(data).not.toMatch(/private-account|buyer@|Order 1 has|omit/);
    expect(JSON.parse(data).rows).toHaveLength(59);
    expect(JSON.parse(data).evidence_kind).toBe("customer");
    expect(JSON.parse(data).rows[0].group).toMatch(/^[a-f0-9]{64}$/);
    await button("Start training on AWS").click();
    await vi.waitFor(() => expect(detail).toHaveBeenCalledOnce());
    expect(close).toHaveBeenCalledOnce();
    expect(writesOf(h.calls)).toHaveLength(3);
});
it("keeps a real file on device in synthetic-only workspaces", async () => {
    const { h } = show(true);
    await pick();
    await expect.element(page.getByText(/limited to synthetic/)).toBeVisible();
    await expect.element(page.getByRole("checkbox")).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
    await button("Change file").click();
    await button("Try a messy sample").click();
    await expect.element(page.getByRole("checkbox")).toBeEnabled();
});

it("keeps short answers optional for company files and replaces the quote before launch", async () => {
    const { h } = show(false, true);
    await pick();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    await page.getByRole("checkbox").click();
    await button("Save dataset and review cost").click();
    const quick = page.getByRole("checkbox", { name: "Short answers" });
    await expect.element(quick).not.toBeChecked();
    await expect.element(button("Start training on AWS")).toBeEnabled();
    await quick.click();
    await expect.element(button("Start training on AWS")).toBeEnabled();
    const posts = writesOf(h.calls);
    expect(posts).toHaveLength(3);
    expect(
        JSON.parse(String(posts[1].options.body)).short_answers,
    ).toBeUndefined();
    expect(JSON.parse(String(posts[2].options.body))).toMatchObject({
        model: "qwen3-06b",
        short_answers: true,
        max_steps: 64,
    });
    await button("Start training on AWS").click();
    const launch = JSON.parse(String(writesOf(h.calls)[3].options.body));
    expect(launch).toMatchObject({
        model: "qwen3-06b",
        recipe: { max_steps: 64, max_length: 512 },
        evaluation: { max_tokens: 32, min_score: 1 },
    });
});

it("quotes the compact preset for the synthetic practice file without spending", async () => {
    const { h } = show(true, true);
    await button("Try a messy sample").click();
    await page.getByRole("checkbox").click();
    await button("Save dataset and review cost").click();
    await expect
        .element(page.getByRole("checkbox", { name: "Short answers" }))
        .toBeChecked();
    await expect.element(button("Start training on AWS")).toBeEnabled();
    const posts = writesOf(h.calls);
    expect(posts).toHaveLength(2);
    expect(JSON.parse(String(posts[1].options.body))).toMatchObject({
        model: "qwen3-06b",
        short_answers: true,
        max_steps: 64,
    });
});
