import { afterEach, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openCostVolumes, openModelCosts } from "./cost-forms.ts";
import {
    costVolumes,
    downloadCostPlan,
    saveCostPlan,
    workflowCostMoney,
    type CostPlanHandle,
} from "./costs.ts";
import { costPlan } from "./testing/fixtures.ts";
import type { CostPlan } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const path = "/v1/environments/reports/run-id/cost-plan";

function setup() {
    const h = connectHarness(createHarness());
    const view = { data: costPlan(), open: true };
    const handle: CostPlanHandle = {
        runId: "run-id",
        get data() {
            return view.data;
        },
        current: () => view.open && h.studio.connected,
        apply(data: CostPlan) {
            view.data = data;
        },
    };
    h.route = async () => {
        throw new Error("No model or compute call is allowed");
    };
    return { h, view, handle };
}

const writes = (h: Harness) =>
    h.calls.filter((c) => c.options.method === "POST");

const submit = (h: Harness, values: Record<string, unknown>) => {
    const request = h.studio.form;
    if (!request) throw new Error("No form is open");
    return request.onSubmit(values, {} as HTMLFormElement);
};

it("test_unknown_stale_and_zero_costs_remain_distinct", () => {
    for (const value of [null, undefined, "", false, {}, "NaN"])
        expect(workflowCostMoney(value)).toBe("Unknown");
    expect(workflowCostMoney("0")).toBe("$0");
    expect(workflowCostMoney("0.000000")).toBe("$0");
    expect(workflowCostMoney("0.000000000001")).toBe("< $0.00000001");
    expect(workflowCostMoney(1234.5)).toBe(
        "$" + (1234.5).toLocaleString(undefined, { maximumFractionDigits: 8 }),
    );
    const plan = costPlan();
    expect(costVolumes(plan)).toBe(
        `100 / ${(1000).toLocaleString()} / ${(10000).toLocaleString()} attempts per month · Setup spread over 12 months · Unsaved starting volumes`,
    );
    plan.record = {};
    plan.revision = 3;
    expect(costVolumes(plan)).toMatch(/· Saved version 3$/);
});

it("test_forms_save_current_revision_clear_blank_fields_and_do_not_dispatch", async () => {
    const { h, view, handle } = setup();
    expect(openModelCosts(h.studio, handle, "baseline")).toBe(true);
    const request = h.studio.form!;
    expect(request.title).toBe("Costs · baseline");
    expect(request.submitLabel).toBe("Save costs");
    expect(request.fields.find((f) => f.name === "training_usd")?.label).toBe(
        "Training (USD over the setup horizon)",
    );
    h.route = async (url, init) => {
        expect(url).toBe(path);
        const body = JSON.parse(String(init.body));
        expect(body.basis_digest).toBe("basis-digest");
        expect(body.expected_revision).toBe(0);
        expect(body.spec.models[0].training_usd).toBeNull();
        expect(body.spec.models[0].reference).toBe("Internal estimate");
        return response(200, { ...costPlan(), revision: 1 });
    };
    await submit(h, {
        price_date: "2026-12-10",
        reference: "Internal estimate",
        inference_billing: "request_charges",
    });
    expect(view.data.revision).toBe(1);
    expect(writes(h)).toHaveLength(1);

    expect(openCostVolumes(h.studio, handle)).toBe(true);
    expect(h.studio.form?.title).toBe("Monthly volume");
    expect(h.studio.form?.submitLabel).toBe("Save volumes");
    await expect(
        submit(h, {
            monthly_tasks_low: 5,
            monthly_tasks_expected: 2,
            monthly_tasks_peak: 10,
        }),
    ).rejects.toThrow(/increasing order/);
    expect(writes(h)).toHaveLength(1);

    h.online = false;
    view.open = false;
    await expect(
        saveCostPlan(h.studio, handle, view.data.spec),
    ).rejects.toThrow(/Reopen/);
    expect(writes(h)).toHaveLength(1);
    expect(openModelCosts(h.studio, handle, "baseline")).toBe(false);
});

it("test_late_save_does_not_replace_another_form_and_late_export_does_not_download", async () => {
    const { h, view, handle } = setup();
    const reply = deferred<Response>();
    h.route = () => reply.wait();
    const pending = saveCostPlan(h.studio, handle, view.data.spec);
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.openForm({ title: "Another form", fields: [], onSubmit() {} });
    reply.resolve(response(200, { ...costPlan(), revision: 1 }));
    await pending;
    expect(view.data.revision).toBe(0);
    expect(h.studio.form?.title).toBe("Another form");

    const exported = deferred<Response>();
    h.route = () => exported.wait();
    const exporting = downloadCostPlan(h.studio, handle, true);
    await expect.poll(() => exported.requested).toBe(true);
    expect(h.calls.at(-1)?.path).toBe(`${path}/history`);
    h.studio.openDetail({
        key: "other",
        title: "Other",
        label: "Other",
        view: "other",
    });
    exported.resolve(response(200, { items: [] }));
    await exporting;
    expect(h.downloads).toHaveLength(0);
    expect(writes(h)).toHaveLength(1);
});

it("downloads the saved cost plan and its history under the run's name", async () => {
    const { h, handle } = setup();
    h.route = async () => response(200, { items: [] });
    await downloadCostPlan(h.studio, handle, false);
    await downloadCostPlan(h.studio, handle, true);
    expect(h.downloads.map((d) => d.filename)).toEqual([
        "workflow-cost-run-id.json",
        "workflow-cost-history-run-id.json",
    ]);
});
