import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";
import { openTrainingRecord } from "./open.ts";
import RecordsPanel from "./records-panel.svelte";
import { recordedRun } from "./testing/draft-fixtures.ts";
import TrainingRecordView from "./training-record-view.svelte";

afterEach(() => {
    vi.unstubAllGlobals();
});

const record = recordedRun({ task: "<img src=x onerror=alert(1)>" });
const path = `/v1/training-records/${record.id}`;

it("test_receipt_is_inspectable_without_a_serving_action_and_untrusted_text_is_escaped", async () => {
    const h = connectHarness(createHarness());
    h.studio.trainingRecords.items = [record];
    h.route = async (url) =>
        url === path ? h.response(200, record) : h.normal(url);
    const context = studioContext(h.studio);
    const table = await render(RecordsPanel, { context });
    await expect.element(page.getByText("11/12 → 4/12")).toBeVisible();
    await expect.element(page.getByText("Below baseline")).toBeVisible();
    await expect.element(page.getByText("Not serving")).toBeVisible();

    await page.getByRole("button", { name: "synthetic-pilot" }).click();
    expect(h.studio.detail).toMatchObject({
        key: `training-record:${record.id}`,
        label: "synthetic/model · Recorded cloud run",
        view: "training-record",
    });
    const detail = await render(TrainingRecordView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    await expect
        .element(detail.getByText(/Quality fell below the baseline/))
        .toBeVisible();
    await expect
        .element(detail.getByText(/Cloud capacity unavailable · 2 attempts/))
        .toBeVisible();
    await expect
        .element(detail.getByText("<img src=x onerror=alert(1)>"))
        .toBeVisible();
    await expect
        .element(detail.getByText(/invoice is not reconciled/))
        .toBeVisible();
    expect(detail.container.querySelector("img")).toBe(null);
    const location = record.spec.artifact_ref;
    if (!location) throw new Error("Missing fixture archive");
    await expect.element(detail.getByText(location)).not.toBeVisible();
    await detail.getByRole("button", { name: "Provenance" }).click();
    await expect.element(detail.getByText(location)).toBeVisible();
    for (const container of [table.container, detail.container]) {
        expect(container.querySelector('a[href^="s3:"]')).toBe(null);
        expect(container.textContent).not.toMatch(
            /Try model|Serve again|New run/,
        );
    }
    expect(h.readTimers()).toHaveLength(0);
    expect(h.calls.some((c) => c.options.method)).toBe(false);
});

it("refreshes recorded runs, shows read notices and searches by name, model or job", async () => {
    const h = connectHarness(createHarness());
    h.studio.trainingRecords = {
        items: [record],
        errors: [{ id: "bad" }],
        next_cursor: "next",
        error: "",
    };
    const other = recordedRun({
        name: "second-run",
        model: "other/model",
        provider_job_name: "job-2",
        evaluation: { total: 4, baseline_passed: 1, trained_passed: 3 },
    });
    other.id = "b".repeat(32);
    h.route = async (url) =>
        url === "/v1/training-records?limit=100"
            ? h.response(200, {
                  items: [record, other],
                  errors: [],
                  next_cursor: null,
              })
            : h.normal(url);
    await render(RecordsPanel, { context: studioContext(h.studio) });
    await expect
        .element(page.getByText("1 recorded run(s) failed integrity checks."))
        .toBeVisible();
    await expect.element(page.getByText(/Latest 100 shown/)).toBeVisible();

    await page
        .getByRole("button", { name: "Refresh recorded training" })
        .click();
    await expect.element(page.getByText("second-run")).toBeVisible();
    await expect.element(page.getByText("Recorded evaluation")).toBeVisible();
    await expect
        .element(page.getByText(/integrity checks/))
        .not.toBeInTheDocument();

    await page
        .getByRole("searchbox", { name: "Search recorded runs" })
        .fill("job-2");
    await expect
        .element(page.getByText("synthetic-pilot"))
        .not.toBeInTheDocument();
    await expect.element(page.getByText("second-run")).toBeVisible();
    await page
        .getByRole("searchbox", { name: "Search recorded runs" })
        .fill("nothing");
    await expect
        .element(page.getByText("No matching recorded runs"))
        .toBeVisible();

    h.route = async () => {
        throw new Error("private");
    };
    await page
        .getByRole("button", { name: "Refresh recorded training" })
        .click();
    await expect
        .element(
            page.getByText(
                /could not be refreshed. Showing the last saved state/,
            ),
        )
        .toBeVisible();
    expect(h.studio.trainingRecords.items).toHaveLength(2);
});

it("a late record read cannot cross into another session or detail", async () => {
    for (const change of [
        (h: ReturnType<typeof createHarness>) => h.studio.epoch++,
        (h: ReturnType<typeof createHarness>) => h.studio.closeDetail(),
    ]) {
        const h = connectHarness(createHarness());
        const gate = deferred<Response>();
        h.route = async (url) => (url === path ? gate.wait() : h.normal(url));
        openTrainingRecord(h.studio, { id: record.id });
        const detail = h.studio.detail as Detail;
        const view = await render(TrainingRecordView, {
            props: { detail },
            context: studioContext(h.studio),
        });
        await vi.waitFor(() => expect(gate.requested).toBe(true));
        change(h);
        gate.resolve(h.response(200, record));
        await new Promise((r) => setTimeout(r, 0));
        expect(h.studio.selected).toBe(null);
        expect(detail.title).toBe("Recorded cloud run");
        expect(view.container.textContent).not.toContain("Execution");
        await view.unmount();
    }
});

it("shows measured cost and task latency alongside the recorded precision", async () => {
    const h = connectHarness(createHarness());
    const saved = recordedRun({
        evaluation: {
            ...record.spec.evaluation,
            benchmarks: [
                {
                    model: "synthetic/model",
                    variant: "packed",
                    scope: "worker",
                    precision: "int4",
                    gpu_count: 2,
                    batch_size: 8,
                    instance_type: "ml.g7e.12xlarge",
                    passed: 7,
                    total: 12,
                    p50_task_ms: 2800,
                    p95_task_ms: 4000,
                    active_compute_estimate_usd: "0.0321",
                },
            ],
        },
    });
    h.route = async (url) =>
        url === path ? h.response(200, saved) : h.normal(url);
    openTrainingRecord(h.studio, saved);
    const component = await render(TrainingRecordView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });
    await expect.element(component.getByText("model · INT4")).toBeVisible();
    await expect.element(component.getByText("7 / 12")).toBeVisible();
    await expect.element(component.getByText("$0.03210")).toBeVisible();
    await expect.element(component.getByText("2.80s")).toBeVisible();
    await expect.element(component.getByText("4.00s")).toBeVisible();
});

it("separates endpoint lifetime from timed compute and preserves the original score", async () => {
    const h = connectHarness(createHarness());
    const saved = {
        ...recordedRun({}),
        measurement_error: true,
        measurements: [
            {
                benchmark: {
                    model: "demo/large",
                    variant: "reference",
                    scope: "endpoint",
                    precision: "bf16",
                    gpu_count: 4,
                    batch_size: 8,
                    instance_type: "ml.g6e.12xlarge",
                    passed: 9,
                    total: 12,
                    p50_task_ms: 4000,
                    p95_task_ms: 5000,
                    active_compute_estimate_usd: "0.080",
                },
                compute_seconds: 180,
                observed_at: "2026-12-21T20:00:00Z",
                compute_estimate_usd: "0.522",
                startup_seconds: 90,
                cost_basis: "provision_to_removal",
                earlier_placements: [
                    {
                        outcome: "worker_startup_failed",
                        elapsed_seconds: 300,
                        compute_upper_bound_usd: "0.45",
                    },
                ],
            },
        ],
    } as const;
    h.route = async (url) =>
        url === path ? h.response(200, saved) : h.normal(url);
    openTrainingRecord(h.studio, record);
    const view = await render(TrainingRecordView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });
    for (const text of [
        "9 / 12",
        "$0.08000",
        "$0.52200 est.",
        "90 s startup",
        "from request to removal",
        "failed verification",
        "Not serving",
    ]) {
        await expect.element(view.getByText(text)).toBeVisible();
    }
    await view.getByText("Earlier attempts (1)").click();
    await expect.element(view.getByText("Worker startup failed")).toBeVisible();
    await expect.element(view.getByText("up to $0.45000 extra")).toBeVisible();
});
