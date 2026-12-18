import { afterEach, expect, it, vi } from "vitest";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import Lab from "./local-lora.svelte";
import Results from "./local-lora-results.svelte";
import type { Trial } from "./local-lora.ts";

afterEach(() => vi.unstubAllGlobals());

const initial: Trial = {
    ready: true,
    sample: [["Order 3 has a hold.", "hold"]],
    recipe: {
        train: 150,
        cases: 2,
        steps: 100,
        epochs: 2,
        rank: 8,
        max_seconds: 600,
    },
    recipe_sha256: "a".repeat(64),
    attempt: null,
    progress: null,
    result_id: null,
    result: null,
};

const attempt = {
    run_id: "991a9bec-a857-4258-bbed-9b167902f16a",
    started_at: "2026-09-01T00:00:00Z",
    status: "running" as const,
    seconds: 24,
};

const completed: Trial = {
    ...initial,
    attempt: { ...attempt, status: "completed" },
    result_id: attempt.run_id,
    result: {
        train_seconds: 13,
        adapter_sha256: "b".repeat(64),
        base: { correct: 1, false_releases: 0, p50_ms: 12, p95_ms: 19 },
        tuned: { correct: 1, false_releases: 1, p50_ms: 11, p95_ms: 22 },
        rows: [
            {
                order: "Order 1 is blocked.",
                expected: "hold",
                base: "hold",
                tuned: "release",
                base_ms: 12,
                tuned_ms: 11,
            },
            {
                order: "Order 2 is ready.",
                expected: "release",
                base: "hold",
                tuned: "release",
                base_ms: 19,
                tuned_ms: 22,
            },
        ],
    },
};

it("only trains on click and reconciles an uncertain write without resubmission", async () => {
    const h = connectHarness(createHarness());
    const writes: unknown[] = [];
    h.route = async (path, options) => {
        if (path !== "/v1/local-lora") return h.normal(path);
        if (options.method === "POST") {
            writes.push(JSON.parse(String(options.body)));
            throw new Error("uncertain write");
        }
        return h.response(200, writes.length ? completed : initial);
    };
    const view = await render(Lab, { context: studioContext(h.studio) });
    const button = (name: string | RegExp) =>
        view.getByRole("button", { name });
    await expect.element(button("Train and compare")).toBeVisible();
    expect(writes).toHaveLength(0);
    await button("Train and compare").click();
    await expect.element(view.getByRole("alert")).toHaveTextContent(/Refresh/);
    expect(writes).toEqual([
        {
            approved: true,
            previous_id: null,
            run_id: expect.any(String),
            recipe_sha256: initial.recipe_sha256,
        },
    ]);
    await button("Refresh run").click();
    await button(/Review results/).click();
    await expect.element(view.getByText(/released one order/)).toBeVisible();
    await expect
        .element(view.getByRole("heading", { name: "Same accuracy" }))
        .toBeVisible();
    await expect
        .element(view.getByText(/1 fixed · 1 regression/))
        .toBeVisible();
    await button(/Changed · 2/).click();
    await expect.element(view.getByText("Order 1 is blocked.")).toBeVisible();
    await expect.element(view.getByText("Order 2 is ready.")).toBeVisible();
    await button(/Regressions · 1/).click();
    await expect.element(view.getByText("Order 1 is blocked.")).toBeVisible();
    await button(/Fixed · 1/).click();
    await expect.element(view.getByText("Order 2 is ready.")).toBeVisible();
    await button("Save report").click();
    expect(h.downloads).toHaveLength(1);
    expect(JSON.parse(await h.downloads[0].blob.text()).rows).toHaveLength(2);
    expect(writes).toHaveLength(1);
});

it("resumes a running job and stops only that ID", async () => {
    const h = connectHarness(createHarness());
    const writes: string[] = [];
    h.route = async (path, options) => {
        if (options.method === "POST") writes.push(path);
        return h.response(
            200,
            writes.length
                ? { ...initial, attempt: { ...attempt, status: "stopped" } }
                : {
                      ...initial,
                      attempt,
                      progress: { phase: "training", completed: 22 },
                  },
        );
    };
    const view = await render(Lab, { context: studioContext(h.studio) });
    await expect
        .element(view.getByText("Training LoRA · 22 / 100"))
        .toBeVisible();
    expect(writes).toHaveLength(0);
    await view.getByRole("button", { name: "Stop run" }).click();
    await expect.element(view.getByText("Training stopped.")).toBeVisible();
    expect(writes).toEqual(["/v1/local-lora/" + attempt.run_id + "/stop"]);
});

const dataset = "d".repeat(64);
const dev = "e".repeat(64);
const reviewed: Trial = {
    ...completed,
    can_predict: true,
    recipe: {
        ...initial.recipe,
        train: 24,
        dataset_id: dataset,
        label_count: 3,
        test_reserved: 4,
        split: "dev",
        audit_sha256: dev,
    },
    coverage: [
        { label: "invoice", train: 12, dev: 1 },
        { label: "damaged", train: 6, dev: 1 },
        { label: "other", train: 6, dev: 0 },
    ],
    result: {
        ...completed.result!,
        base: { ...completed.result!.base, correct: 2 },
        tuned: { ...completed.result!.tuned, false_releases: 0 },
        labels: ["damaged", "invoice", "other"],
        rows: [
            {
                order: "New billing issue",
                base: "invoice",
                expected: "invoice",
                tuned: "invoice",
                base_ms: 4,
                tuned_ms: 6,
            },
            {
                order: "Broken unit",
                base: "damaged",
                expected: "damaged",
                tuned: "invoice",
                base_ms: 5,
                tuned_ms: 6,
            },
        ],
    },
};

it("keeps a mismatched dataset or development split out of the review", async () => {
    const h = connectHarness(createHarness());
    h.route = async () => h.response(200, reviewed);
    const view = await render(Lab, {
        props: { dataset, dev: "a".repeat(64) },
        context: studioContext(h.studio),
    });
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/Dataset changed/);
    expect(
        view.getByRole("button", { name: /Download adapter/ }).query(),
    ).toBeNull();
    expect(
        view.getByRole("button", { name: /Train again/ }).query(),
    ).toBeNull();
});

it("compares several inputs only on request and refuses a partial reply", async () => {
    const h = connectHarness(createHarness());
    const writes: unknown[] = [];
    const base = "/v1/local-lora/datasets/" + dataset;
    const pair = {
        base: { label: "outgoing", ms: 21 },
        tuned: { label: "service", ms: 24 },
    };
    h.route = async (path, options) => {
        if (path === base && options.method !== "POST")
            return h.response(200, reviewed);
        if (path !== base + "/" + attempt.run_id + "/predict")
            return h.normal(path);
        writes.push(JSON.parse(String(options.body)));
        return h.response(200, {
            dataset_id: dataset,
            run_id: attempt.run_id,
            adapter_sha256: reviewed.result!.adapter_sha256,
            retained: false,
            provider_requests: 0,
            seconds: 4.2,
            predictions:
                writes.length === 1
                    ? [pair]
                    : [pair, { base: pair.base, tuned: pair.base }],
        });
    };
    const view = await render(Lab, {
        props: { dataset, dev },
        context: studioContext(h.studio),
    });
    await view.getByRole("button", { name: /Review results/ }).click();
    const mode = view.getByRole("checkbox", { name: "One per line" });
    await mode.click();
    const input = view.getByRole("textbox", { name: "Try several inputs" });
    await input.fill("repair\n  REPAIR  ");
    await expect.element(view.getByText(/Remove the duplicate/)).toBeVisible();
    await input.fill("Straße reparieren\nSTRASSE   REPARIEREN");
    await expect
        .element(view.getByText(/Remove the duplicate at input 2/))
        .toBeVisible();
    await expect
        .element(view.getByRole("button", { name: "Compare predictions" }))
        .toBeDisabled();
    await input.fill("repair\n" + "é".repeat(193));
    await expect
        .element(view.getByText(/Shorten input 2 by 2 bytes/))
        .toBeVisible();
    await input.fill(
        Array.from({ length: 9 }, (_, i) => "request " + i).join("\n"),
    );
    await expect.element(view.getByText(/Use up to 8 inputs/)).toBeVisible();
    await expect
        .element(view.getByRole("button", { name: "Compare predictions" }))
        .toBeDisabled();
    expect(writes).toHaveLength(0);
    await input.fill("  Inspect the shaft \n\nBook the truck");
    const compare = view.getByRole("button", { name: "Compare 2 inputs" });
    await compare.click();
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/verify the predictions/);
    expect(view.getByRole("status").query()).toBeNull();
    await compare.click();
    const status = view.getByRole("status");
    await expect
        .element(status)
        .toHaveTextContent(
            /2.10s per input on average. Label times include waiting in the batch/,
        );
    await expect
        .element(status)
        .toHaveTextContent(
            /Inspect the shaft.*Changed.*service.*Book the truck/s,
        );
    expect(writes[1]).toEqual({
        approved: true,
        prompt: ["Inspect the shaft", "Book the truck"],
        adapter_sha256: reviewed.result!.adapter_sha256,
    });
    await mode.click();
    expect(view.getByRole("status").query()).toBeNull();
    await view.getByRole("button", { name: "Clear", exact: true }).click();
    await expect
        .element(view.getByRole("textbox", { name: "Try a new input" }))
        .toHaveValue("");
    expect(writes).toHaveLength(2);
});

it("shows label gaps and binds a fresh prediction to the reviewed adapter", async () => {
    const h = connectHarness(createHarness());
    const writes: unknown[] = [];
    const base = "/v1/local-lora/datasets/" + dataset;
    h.route = async (path, options) => {
        if (path === base && options.method !== "POST")
            return h.response(200, reviewed);
        if (path !== base + "/" + attempt.run_id + "/predict")
            return h.normal(path);
        writes.push(JSON.parse(String(options.body)));
        return h.response(200, {
            dataset_id: dataset,
            run_id: attempt.run_id,
            adapter_sha256: reviewed.result!.adapter_sha256,
            retained: false,
            provider_requests: 0,
            seconds: 3.04,
            base: { label: "other", ms: 123 },
            tuned: { label: "invoice", ms: 151 },
        });
    };
    const view = await render(Lab, {
        props: { dataset, dev },
        context: studioContext(h.studio),
    });
    await expect
        .element(view.getByText(/No development examples for/))
        .toBeVisible();
    await view.getByRole("button", { name: /Review results/ }).click();
    await expect.element(view.getByText("Broken unit")).toBeVisible();
    expect(view.getByText(/False releases/).query()).toBeNull();
    await expect
        .element(view.getByText("1 fewer correct answer"))
        .toBeVisible();
    await expect
        .element(
            view.getByText(
                /Development set · 2 checks · 0 fixed · 1 regression/,
            ),
        )
        .toBeVisible();
    await view.getByRole("button", { name: "Changed · 1" }).click();
    await expect.element(view.getByText("Broken unit")).toBeVisible();
    expect(view.getByText("New billing issue").query()).toBeNull();
    const input = view.getByRole("textbox", { name: "Try a new input" });
    await input.fill("Please update this bill");
    expect(writes).toHaveLength(0);
    await view.getByRole("button", { name: "Compare predictions" }).click();
    await expect
        .element(view.getByRole("status"))
        .toHaveTextContent(/3.0s including model loading/);
    expect(writes).toEqual([
        {
            approved: true,
            prompt: "Please update this bill",
            adapter_sha256: reviewed.result!.adapter_sha256,
        },
    ]);
    await input.fill("Another question");
    expect(view.getByRole("status").query()).toBeNull();
});

it("keeps custom inputs and invalid predictions legible without order-specific labels", async () => {
    const result = reviewed.result!;
    const prompt = "Billing follow-up. Reply hold or release.";
    const view = await render(Results, {
        props: {
            result: {
                ...result,
                rows: [
                    result.rows[0],
                    { ...result.rows[1], order: prompt, tuned: null },
                ],
            },
        },
    });
    const list = view.getByRole("list", { name: "Development results" });
    await expect.element(list.getByText(prompt)).toBeVisible();
    await expect.element(list.getByText("Invalid")).toBeVisible();
    await view.getByRole("button", { name: "Fixed · 0" }).click();
    await expect
        .element(view.getByText("No matches in this group."))
        .toBeVisible();
});

it("previews only training names on click and pins that mapping to the approved run", async () => {
    const h = connectHarness(createHarness());
    const base = "/v1/local-lora/datasets/" + dataset;
    const calls: unknown[] = [];
    const pairs = [
        { label: "invoice", name: "Billing" },
        { label: "damaged", name: "Repairs" },
        { label: "other", name: "Support" },
    ];
    const raw = {
        ...reviewed,
        coverage: [
            ...reviewed.coverage!,
            { label: "dev-only", train: 0, dev: 2 },
        ],
    };
    const named = {
        ...raw,
        recipe: { ...raw.recipe, label_names_sha256: "f".repeat(64) },
        recipe_sha256: "2".repeat(64),
        label_names: [...pairs].reverse(),
    };
    let wrong = true;
    h.route = async (path, options) => {
        if (options.method !== "POST") return h.response(200, raw);
        calls.push([path, JSON.parse(String(options.body))]);
        if (path === base + "/preview") {
            return h.response(
                200,
                wrong ? { ...named, label_names: pairs.slice(1) } : named,
            );
        }
        return h.response(202, named);
    };
    const view = await render(Lab, {
        props: { dataset, dev },
        context: studioContext(h.studio),
    });
    const train = view.getByRole("button", { name: "Train again" });
    const checkbox = view.getByRole("checkbox", {
        name: "Train with label names",
    });
    await checkbox.click();
    await expect.element(train).toBeDisabled();
    expect(
        view.getByRole("textbox", { name: "Name for dev-only" }).query(),
    ).toBeNull();
    const input = (label: string) =>
        view.getByRole("textbox", { name: "Name for " + label });
    for (const { label, name } of pairs) await input(label).fill(name);
    await input("other").fill("  REPAIRS ");
    await expect.element(train).toBeDisabled();
    await expect
        .element(view.getByText(/different name for each label/))
        .toBeVisible();
    await input("other").fill("Support ");
    await checkbox.click();
    await checkbox.click();
    await expect.element(input("other")).toHaveValue("Support ");
    expect(calls).toHaveLength(0);
    await train.click();
    await expect.element(view.getByText(/preview changed/)).toBeVisible();
    const preview = [base + "/preview", { label_names: pairs }];
    expect(calls).toEqual([preview]);
    wrong = false;
    await view.getByRole("button", { name: "Refresh run" }).click();
    await train.click();
    await expect.poll(() => calls.length).toBe(3);
    expect(calls).toEqual([
        preview,
        preview,
        [
            base,
            {
                label_names: pairs,
                recipe_sha256: named.recipe_sha256,
                previous_id: attempt.run_id,
                run_id: expect.any(String),
                approved: true,
            },
        ],
    ]);
});

it("returns to raw labels using a new preview without changing the saved report", async () => {
    const h = connectHarness(createHarness());
    const base = "/v1/local-lora/datasets/" + dataset;
    const named = {
        ...reviewed,
        recipe: { ...reviewed.recipe, label_names_sha256: "f".repeat(64) },
        recipe_sha256: "2".repeat(64),
        label_names: reviewed.coverage!.map(({ label }) => ({
            label,
            name: label.toUpperCase(),
        })),
    };
    const writes: unknown[] = [];
    h.route = async (path, options) => {
        if (options.method !== "POST") return h.response(200, named);
        writes.push([path, JSON.parse(String(options.body))]);
        return h.response(200, reviewed);
    };
    const view = await render(Lab, {
        props: { dataset, dev },
        context: studioContext(h.studio),
    });
    const checkbox = view.getByRole("checkbox", {
        name: "Train with label names",
    });
    await expect.element(checkbox).toBeChecked();
    await checkbox.click();
    await expect
        .element(view.getByText(/next run will use your original labels/))
        .toBeVisible();
    expect(writes).toHaveLength(0);
    await view.getByRole("button", { name: "Train again" }).click();
    await expect.poll(() => writes.length).toBe(2);
    expect(writes).toEqual([
        [base + "/preview", { label_names: null }],
        [
            base,
            {
                recipe_sha256: reviewed.recipe_sha256,
                previous_id: attempt.run_id,
                run_id: expect.any(String),
                approved: true,
            },
        ],
    ]);
});

it("compares the same dev cases against the last adapter or the base model", async () => {
    const h = connectHarness(createHarness());
    const result = {
        ...reviewed.result!,
        previous: {
            run_id: "a213ea92-8232-4403-9180-b75d5dc34217",
            recipe_sha256: "a".repeat(64),
            adapter_sha256: "b".repeat(64),
            named: false,
            tuned: { ...reviewed.result!.base, correct: 0 },
            fixed: 1,
            regressions: 0,
        },
        rows: reviewed.result!.rows.map((row) => ({
            ...row,
            previous: "other",
            previous_ms: 9,
        })),
    };
    const view = await render(Results, {
        props: { result, named: true },
        context: studioContext(h.studio),
    });
    const button = (name: string | RegExp) =>
        view.getByRole("button", { name });
    await expect
        .element(view.getByRole("heading", { name: "1 more correct answer" }))
        .toBeVisible();
    await expect.element(view.getByText("Original labels")).toBeVisible();
    await button(/Fixed · 1/).click();
    await expect.element(view.getByText("New billing issue")).toBeVisible();
    await expect
        .element(view.getByText("other", { exact: true }))
        .toBeVisible();
    await button("Base model").click();
    await expect
        .element(view.getByRole("heading", { name: "1 fewer correct answer" }))
        .toBeVisible();
    await button(/Regressions · 1/).click();
    await expect.element(view.getByText("Broken unit")).toBeVisible();
    await button("Previous run").click();
    await expect
        .element(button(/Misses · 1/))
        .toHaveAttribute("aria-pressed", "true");
    await expect.element(button(/Regressions · 0/)).toBeVisible();
});

it("previews order arithmetic on click and refuses a stale input format", async () => {
    const h = connectHarness(createHarness());
    const base = "/v1/local-lora/datasets/" + dataset;
    const sheet = { ...reviewed, can_calculate_balance: true };
    const formatted = {
        ...sheet,
        recipe: { ...sheet.recipe, order_balance: "v1" },
        recipe_sha256: "9".repeat(64),
    };
    const calls: unknown[] = [];
    h.route = async (path, options) => {
        if (options.method !== "POST") return h.response(200, sheet);
        calls.push([path, JSON.parse(String(options.body))]);
        return h.response(200, calls.length === 1 ? sheet : formatted);
    };
    const view = await render(Lab, {
        props: { dataset, dev },
        context: studioContext(h.studio),
    });
    const input = view.getByRole("checkbox", {
        name: "Calculate order balance",
    });
    const launch = view.getByRole("button", { name: "Train again" });
    await expect.element(input).not.toBeChecked();
    await input.click();
    expect(calls).toEqual([]);
    await launch.click();
    await expect.element(view.getByText(/preview changed/)).toBeVisible();
    const preview = [
        base + "/preview",
        { label_names: null, order_balance: true },
    ];
    expect(calls).toEqual([preview]);
    await view.getByRole("button", { name: "Refresh run" }).click();
    await launch.click();
    await expect.poll(() => calls.length).toBe(3);
    expect(calls).toEqual([
        preview,
        preview,
        [
            base,
            {
                order_balance: true,
                recipe_sha256: formatted.recipe_sha256,
                previous_id: attempt.run_id,
                run_id: expect.any(String),
                approved: true,
            },
        ],
    ]);
});
