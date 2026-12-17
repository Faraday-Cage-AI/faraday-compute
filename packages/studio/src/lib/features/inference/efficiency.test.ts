import { expect, it } from "vitest";
import {
    aggregate,
    presets,
    modes,
    display,
    order,
    type Run,
    type Pass,
} from "./efficiency.ts";
const pass: Pass = {
    model: "small",
    device: "test",
    compute: "bfloat16",
    repeat: 1,
    bits: 16,
    width: 32,
    mode: "prefix",
    weight_bytes: 2 ** 30,
    load_s: 18,
    count: 5,
    correct: 4,
    false_ship: 1,
    truncated: 0,
    seconds: 1,
    p50_ms: 100,
    p95_ms: 200,
    hourly_usd: 3.6,
    processed_tokens: 80,
    generated_tokens: 20,
    reused_tokens: 20,
    warm_usd: 0.001,
};
const run: Run = {
    id: "1",
    source: "aws",
    model: "small",
    started: "",
    state: "completed",
    rows: [
        pass,
        {
            ...pass,
            repeat: 2,
            seconds: 2,
            correct: 3,
            p95_ms: 410,
            warm_usd: 0.002,
        },
    ],
};
it("combines repeats within a single run using total spend, completed tasks and worst p95", () => {
    const [r] = aggregate([run]);
    expect(r.accuracy).toBe(70);
    expect(r.p95).toBe(410);
    expect(r.price).toBeCloseTo(0.3);
    expect(r.good).toBeCloseTo(3 / 7);
    expect(r.speed).toBeCloseTo(10 / 3);
    expect(r.reuse).toBe(25);
    expect(r.million).toBeCloseTo(15);
    expect(display(r, "bits")).toBe("BF16");
    expect(display(r, "price")).toBe("$0.30000");
});
it("keeps unknown cost last, suppresses failed runs and never pools separate jobs", () => {
    const unknown: Run = {
        ...run,
        id: "2",
        rows: [{ ...pass, hourly_usd: null, warm_usd: null }],
    };
    const rows = aggregate([
        unknown,
        run,
        { ...run, id: "3", state: "failed" },
        { ...run, id: "4", rows: [{ ...pass, correct: 0, warm_usd: 0.02 }] },
    ]);
    expect(rows).toHaveLength(3);
    expect(order(rows, "good", true)[0].good).toBeCloseTo(3 / 7);
    expect(order(rows, "price", false).at(-1)?.price).toBeNull();
    expect(order(rows, "price", false)[0].good).toBeNull();
    expect(display(rows[0], "price")).toBe("—");
});
it("weights finished work by decoder steps and keeps missing counters unknown", () => {
    const [r] = aggregate([
        {
            ...run,
            rows: [
                { ...pass, decode_steps: 40, finished_steps: 5 },
                { ...pass, decode_steps: 60, finished_steps: 30 },
            ],
        },
    ]);
    expect(display(r, "waste")).toBe("35.0%");
    expect(display(aggregate([run])[0], "waste")).toBe("—");
    const [active] = aggregate([
        {
            ...run,
            rows: [
                {
                    ...pass,
                    mode: "compact",
                    decode_steps: 15,
                    finished_steps: 0,
                },
            ],
        },
    ]);
    expect(display(active, "waste")).toBe("0.0%");
});

it("separates paired results and does not sum the shared fit on repeats", () => {
    const tuned = { ...pass, calibrated: true, fit_s: 3, fit_usd: 0.004 };
    const rows = aggregate([
        { ...run, rows: [pass, tuned, { ...tuned, repeat: 2 }] },
    ]);
    expect(rows).toHaveLength(2);
    expect(rows[0].adjustment).toBe("Original");
    expect(rows[0].fit).toBeNull();
    expect(rows[1].adjustment).toBe("Calibrated");
    expect(rows[1].repeats).toBe(2);
    expect(rows[1].fit).toBe(3);
    expect(display(rows[1], "fitCost")).toBe("$0.00400");
});

it("compares repeated instructions at the same width without combining the passes", () => {
    expect(presets.instructions).toEqual(["adaptive", "grouped"]);
    expect(modes.grouped).toBe("Repeated instructions");
    const rows = aggregate([
        {
            ...run,
            rows: [
                { ...pass, mode: "adaptive", reused_tokens: 0 },
                { ...pass, mode: "grouped", reused_tokens: 40 },
            ],
        },
    ]);
    expect(rows).toHaveLength(2);
    expect(rows.map((r) => r.reuse ?? -1).sort((a, b) => a - b)).toEqual([
        0, 50,
    ]);
});

it("shows the lowest task accuracy across repeats only for mixed studies", () => {
    const [single] = aggregate([run]);
    expect(single.weakest).toBeNull();
    const [mixed] = aggregate([
        {
            ...run,
            rows: run.rows.map((p, i) => ({
                ...p,
                worst_task_accuracy: i ? 0 : 0.75,
            })),
        },
    ]);
    expect(display(mixed, "weakest")).toBe("0.0%");
});

it("keeps restricted output, decoder depth and calibration distinct", () => {
    const first = {
        ...pass,
        classifier_layers: 1,
        total_layers: 36,
        label_count: 4,
    };
    const rows = aggregate([
        {
            ...run,
            rows: [
                pass,
                first,
                { ...first, calibrated: true },
                { ...first, classifier_layers: 36 },
            ],
        },
    ]);
    expect(rows.map((r) => r.decoder)).toEqual([
        "Full vocabulary",
        "2 labels · 1/36 layers",
        "2 labels · 1/36 layers",
        "2 labels · 36/36 layers",
    ]);
    expect(rows.every((r) => r.repeats === 1)).toBe(true);
});

it("does not price calculated fields as generated tokens", () => {
    const [row] = aggregate([
        {
            ...run,
            rows: [
                {
                    ...pass,
                    mode: "operands",
                    generated_tokens: 0,
                    fit_s: 0.8,
                    decode_steps: 0,
                },
            ],
        },
    ]);
    expect(row.decoder).toBe("Fields + arithmetic");
    expect(row.adjustment).toBe("Trained");
    expect(row.million).toBeNull();
    expect(row.reuse).toBeNull();
    expect(display(row, "good")).toBe("$" + ((1000 * 0.001) / 4).toFixed(5));
    expect(presets.documents).toEqual(["grouped", "operands"]);
});

it("separates full and shortened readers for the same model", () => {
    const original = { ...pass, mode: "operands" as const };
    const rows = aggregate([
        {
            ...run,
            rows: [
                original,
                { ...original, document_layers: 3, total_layers: 36 },
                { ...original, document_layers: 1, total_layers: 36 },
                {
                    ...original,
                    document_layers: 1,
                    total_layers: 36,
                    field_kernel: "compact",
                },
                {
                    ...original,
                    document_layers: 1,
                    total_layers: 36,
                    field_kernel: "attention",
                },
            ],
        },
    ]);
    expect(rows.map((row) => row.decoder)).toEqual([
        "Fields + arithmetic",
        "Fields · 3/36 layers",
        "Fields · 1/36 layers",
        "Fields · 1/36 layers · compact",
        "Fields · 1/36 layers · attention",
    ]);
});

it("shows no price when even one repeat is missing its spend", () => {
    const [row] = aggregate([
        { ...run, rows: [pass, { ...pass, repeat: 2, warm_usd: null }] },
    ]);
    expect(row.price).toBeNull();
    expect(row.good).toBeNull();
    expect(row.million).toBeNull();
    expect(display(row, "price")).toBe("—");
});
