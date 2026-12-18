import "../../../routes/layout.css";
import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import Evaluation from "./local-evaluation.svelte";
import {
    caseDigest,
    comparison,
    openCases,
    prepareCases,
    verifyReceipt,
    verifyComparison,
    type PairedReceipt,
    type ModelPair,
    type Receipt,
} from "./local-evaluation.ts";

afterEach(() => vi.unstubAllGlobals());

const run = {
    dataset: "a".repeat(64),
    run: "12345678-abcd-4321-abcd-0123456789ab",
    adapter: "d".repeat(64),
    labels: ["B04", "S08"],
    names: [
        { label: "B04", name: "Billing" },
        { label: "S08", name: "Shipping" },
    ],
};
const cases = [
    { prompt: "Was my bill paid?", expected: "B04" },
    { prompt: "Change the loading dock", expected: "S08" },
    { prompt: "Send the parts tomorrow", expected: "S08" },
];
const csv =
    "prompt,expected,email\n" +
    cases
        .map((x) => x.prompt + "," + x.expected + ",private@example.org")
        .join("\n");
const guess = (label: string | null, ms: number) => ({ label, ms });

async function scores(): Promise<Receipt> {
    return {
        run_id: run.run,
        dataset_id: run.dataset,
        adapter_sha256: run.adapter,
        cases_sha256: await caseDigest(cases),
        seconds: 2.9,
        retained: false,
        provider_requests: 0,
        predictions: [
            { base: guess("S08", 140), tuned: guess("B04", 130) },
            { base: guess("S08", 130), tuned: guess("B04", 180) },
            { base: guess(null, 160), tuned: guess("S08", 110) },
        ],
        scores: { base_correct: 1, tuned_correct: 2, fixed: 2, regressions: 1 },
    };
}

async function show(data: Receipt | PairedReceipt, pair?: ModelPair) {
    const h = connectHarness(createHarness());
    const requests: unknown[] = [];
    h.route = async (path, options) => {
        requests.push([path, JSON.parse(String(options.body))]);
        return h.response(200, data);
    };
    const save = vi.spyOn(h.studio, "saveJson").mockImplementation(() => {});
    const view = await render(Evaluation, {
        props: { run, disabled: false, pair, improve: vi.fn() },
        context: studioContext(h.studio),
    });
    return { view, requests, save };
}

const upload = (value: string, name = "input.csv") =>
    page.getByLabelText("Evaluation file").upload(new File([value], name));
const button = (name: string | RegExp) =>
    page.getByRole("button", { name, exact: typeof name === "string" });

it("projects the selected columns on approval, scores the file and downloads no prompt text", async () => {
    const data = await scores();
    const { view, requests, save } = await show(data);
    await upload(csv);
    await expect.element(view.getByText(cases[0].prompt)).toBeVisible();
    expect(requests).toHaveLength(0);
    await button("Score 3 cases").click();
    await expect.element(view.getByText("2 of 3 correct")).toBeVisible();
    expect(requests).toEqual([
        [
            "/v1/local-lora/datasets/" +
                run.dataset +
                "/" +
                run.run +
                "/evaluate",
            { approved: true, cases, adapter_sha256: run.adapter },
        ],
    ]);
    await button("Save scores").click();
    expect(save).toHaveBeenCalledWith(data, "scores-" + run.run + ".json");
    expect(JSON.stringify(save.mock.calls)).not.toContain("my bill");
    const previous = {
        ...data,
        run_id: "23456789-abcd-4321-abcd-123456789abc",
        predictions: data.predictions.map((pair) => ({
            ...pair,
            tuned: pair.base,
        })),
        scores: { base_correct: 1, tuned_correct: 1, fixed: 0, regressions: 0 },
    };
    const add = (value: unknown) =>
        page
            .getByLabelText("Compare with saved scores")
            .upload(new File([JSON.stringify(value)], "saved.json"));
    await add({
        ...previous,
        cases_sha256: await caseDigest([...cases].reverse()),
    });
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/same order/);
    await add(previous);
    await expect
        .element(button("Saved scores"))
        .toHaveAttribute("aria-pressed", "true");
    await button(/Regressions · 1/).click();
    await expect
        .element(view.getByText("Change the loading dock"))
        .toBeVisible();
    await page
        .getByRole("combobox", { name: "Filter decisions" })
        .selectOptions("B04");
    await expect.element(button(/Regressions · 0/)).toBeVisible();
    expect(view.getByText(/All 3 answers were/).query()).toBeNull();
    await expect.element(view.getByText("1 more correct answer")).toBeVisible();
    await button("Remove saved scores").click();
    await button("Clear file").click();
    expect(button("Save scores").query()).toBeNull();
    expect(requests).toHaveLength(1);
});

it("rejects a partial report and private, duplicated or unknown rows as one unit", async () => {
    const { requests, view } = await show({
        ...(await scores()),
        predictions: [],
    });
    for (const row of [
        "Who is user@example.org?,B04",
        "WAS  MY BILL PAID?,S08",
        "New request,Fixtures",
        "New request,",
    ]) {
        await upload(csv + row + ",unused\n");
        await expect.element(view.getByRole("alert")).toBeVisible();
        expect(button(/Score 3/).query()).toBeNull();
        await button("Clear file").click();
    }
    expect(requests).toHaveLength(0);
    await upload(csv);
    await button("Score 3 cases").click();
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/complete evaluation/);
    expect(button("Save scores").query()).toBeNull();
    expect(requests).toHaveLength(1);
});

it("checks score totals, exact response binding, shape and timings", async () => {
    const data = await scores();
    for (const edit of [
        { adapter_sha256: "0".repeat(64) },
        { dataset_id: "0".repeat(64) },
        { run_id: crypto.randomUUID() },
        { cases_sha256: await caseDigest(cases.slice(1)) },
        { seconds: NaN },
        { extra: "prompt" },
        { scores: { ...data.scores, fixed: 0 } },
        {
            predictions: [
                { ...data.predictions[0], base: guess("Unknown", 20) },
                ...data.predictions.slice(1),
            ],
        },
        {
            predictions: [
                { ...data.predictions[0], base: guess("S08", -1) },
                ...data.predictions.slice(1),
            ],
        },
    ]) {
        expect(() =>
            verifyReceipt({ ...data, ...edit }, cases, data.cases_sha256, run),
        ).toThrow();
    }
    expect(() =>
        verifyReceipt(data, cases, data.cases_sha256, run, true),
    ).toThrow();
    const result = comparison(cases, run.labels, data);
    expect(result.tuned).toMatchObject({
        p50_ms: 130,
        p95_ms: 180,
        correct: 2,
    });
    const many = Array.from({ length: 65 }, (_, i) => ({
        prompt: "Item " + i,
        answer: "B04",
    }));
    expect(() => openCases(JSON.stringify(many), "cases.json")).toThrow(/64/);
    const small = openCases("topic\tcode\nQuestion\tS08\n", "extra.tsv");
    expect(prepareCases(small.file, "topic", "code", run.labels).cases).toEqual(
        [{ prompt: "Question", expected: "S08" }],
    );
});

const earlier = {
    run: "456789ab-dead-45ef-b194-781234567890",
    adapter: "f".repeat(64),
};
const pair = { pin: "1".repeat(64), earlier, active: earlier.run };
async function joint(): Promise<PairedReceipt> {
    const latest = await scores();
    return {
        latest,
        review_sha256: pair.pin,
        earlier: {
            ...latest,
            run_id: earlier.run,
            adapter_sha256: earlier.adapter,
            predictions: latest.predictions.map(({ base }) => ({
                base,
                tuned: base,
            })),
            scores: {
                base_correct: 1,
                tuned_correct: 1,
                fixed: 0,
                regressions: 0,
            },
        },
    };
}

it("compares both adapters on one upload, inspects changes and saves reusable scores", async () => {
    const result = await joint();
    const { view, requests, save } = await show(result, pair);
    await upload(csv);
    await expect
        .element(page.getByRole("checkbox", { name: /Compare the new model/ }))
        .toBeChecked();
    expect(requests).toHaveLength(0);
    const panel = button("Compare on 3 cases")
        .element()
        .closest<HTMLElement>('section[aria-label="Test a new file"]')!;
    panel.style.width = "218px";
    await button("Compare on 3 cases").click();
    await expect.element(view.getByText("1 more correct answer")).toBeVisible();
    await expect
        .element(view.getByText(/Earlier 456789ab \(current\)/))
        .toBeVisible();
    expect(requests).toEqual([
        [
            "/v1/local-lora/datasets/" +
                run.dataset +
                "/" +
                run.run +
                "/evaluate",
            {
                approved: true,
                cases,
                adapter_sha256: run.adapter,
                compare_to: pair.pin,
            },
        ],
    ]);
    await expect
        .element(button("Earlier model"))
        .toHaveAttribute("aria-pressed", "true");
    await button(/Regressions · 1/).click();
    await expect.element(view.getByText(cases[1].prompt)).toBeVisible();
    await button("Base model").click();
    await expect
        .element(button("Earlier model"))
        .toHaveAttribute("aria-pressed", "false");
    expect(panel.scrollWidth).toBeLessThanOrEqual(panel.clientWidth + 1);
    await button("Save new scores").click();
    await button("Save earlier scores").click();
    expect(save.mock.calls).toEqual([
        [result.latest, "scores-" + run.run + ".json"],
        [result.earlier, "scores-" + earlier.run + ".json"],
    ]);
    expect(JSON.stringify(save.mock.calls)).not.toContain("paid?");
    expect(requests).toHaveLength(1);
    await button("Clear file").click();
    expect(button("Save earlier scores").query()).toBeNull();
});

it("flags a misleading gain and takes the user to all misses without scoring again", async () => {
    const data = await joint();
    data.earlier.predictions.forEach((p) => (p.tuned = guess("B04", 60)));
    data.latest.predictions.forEach((p) => (p.tuned = guess("S08", 70)));
    data.earlier.scores = {
        base_correct: 1,
        tuned_correct: 1,
        fixed: 1,
        regressions: 1,
    };
    data.latest.scores = {
        base_correct: 1,
        tuned_correct: 2,
        fixed: 1,
        regressions: 0,
    };
    const { view, requests } = await show(data, pair);
    await upload(csv);
    await button("Compare on 3 cases").click();
    await expect.element(view.getByText("1 more correct answer")).toBeVisible();
    await expect
        .element(view.getByText(/All 3 answers were “B04”/))
        .toBeVisible();
    await button("Base model").click();
    expect(view.getByText(/All 3 answers were “B04”/).query()).toBeNull();
    const filter = page.getByRole("combobox", { name: "Filter decisions" });
    await filter.selectOptions("S08");
    await button(/All · 2/).click();
    await expect
        .element(
            view.getByText(
                "All 3 answers were “S08”. These cases need 2 labels.",
            ),
        )
        .toBeVisible();
    await button("Review misses").click();
    await expect.element(filter).toHaveValue("");
    await expect
        .element(button(/Misses · 1/))
        .toHaveAttribute("aria-pressed", "true");
    await expect
        .element(view.getByRole("list", { name: "Development results" }))
        .toHaveFocus();
    await expect.element(view.getByText(cases[0].prompt)).toBeVisible();
    expect(requests).toHaveLength(1);
});

it("distinguishes invalid predictions from correct repeated answers on a one-label file", async () => {
    const data = await scores();
    const single = cases.slice(1);
    data.cases_sha256 = await caseDigest(single);
    data.predictions = single.map(() => ({
        base: guess("S08", 60),
        tuned: guess(null, 70),
    }));
    data.scores = {
        base_correct: 2,
        tuned_correct: 0,
        fixed: 0,
        regressions: 2,
    };
    const { view } = await show(data);
    await upload(
        "prompt,expected\n" +
            single.map((c) => c.prompt + "," + c.expected).join("\n"),
    );
    await button("Score 2 cases").click();
    await expect
        .element(view.getByText("No valid answers in 2 cases."))
        .toBeVisible();
    expect(view.getByText(/All 2 answers were/).query()).toBeNull();
});

it("can score just the latest when both models exist", async () => {
    const { requests } = await show(await scores(), pair);
    await upload(csv);
    await page.getByRole("checkbox", { name: /Compare the new model/ }).click();
    await button("Score 3 cases").click();
    await expect.element(button("Save scores")).toBeVisible();
    expect(JSON.stringify(requests)).not.toContain("compare_to");
    await button("Clear file").click();
    await upload(csv);
    await expect.element(button("Compare on 3 cases")).toBeVisible();
});

it("discards both sides if either receipt or its approval changed", async () => {
    const data = await joint();
    const hash = await caseDigest(cases);
    const verify = (v: PairedReceipt) =>
        verifyComparison(v, cases, hash, run, pair);
    verify(data);
    expect(() => verify({ ...data, review_sha256: "b".repeat(64) })).toThrow();
    for (const key of ["earlier", "latest"] as const) {
        for (const edit of [
            { run_id: run.dataset },
            { seconds: data.latest.seconds + 1 },
            { cases_sha256: "5".repeat(64) },
            { adapter_sha256: "c".repeat(64) },
            { predictions: [] },
            { retained: true },
            { scores: data[key === "earlier" ? "latest" : "earlier"].scores },
        ]) {
            expect(() =>
                verify({ ...data, [key]: { ...data[key], ...edit } }),
            ).toThrow();
        }
    }
    const { view } = await show({ ...data, earlier: data.latest }, pair);
    await upload(csv);
    await button("Compare on 3 cases").click();
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/complete evaluation/);
    expect(button("Save earlier scores").query()).toBeNull();
    expect(button("Save new scores").query()).toBeNull();
});

it("counts false shipments in both files and keeps unseen grades in the denominator", async () => {
    const labels = ["hold", "ship"];
    const items = cases.map((c, i) => ({
        ...c,
        expected: i === 1 ? "ship" : "hold",
    }));
    const data: Receipt = {
        ...(await scores()),
        review_qa: [3],
        cases_sha256: await caseDigest(items),
        predictions: [
            { base: guess("ship", 10), tuned: guess("hold", 10) },
            { base: guess("ship", 10), tuned: guess("ship", 10) },
            { base: guess("ship", 10), tuned: guess("ship", 10) },
        ],
        scores: { base_correct: 1, tuned_correct: 2, fixed: 1, regressions: 0 },
    };
    const earlier = {
        ...data,
        review_qa: [1, 3],
        predictions: data.predictions.map((row) => ({
            ...row,
            tuned: row.base,
        })),
    };
    const report = comparison(items, labels, data, earlier);
    expect(report.rows).toHaveLength(3);
    expect(report.tuned.false_releases).toBe(1);
    expect(report.base.false_releases).toBe(2);
    expect(report.previous?.tuned.false_releases).toBe(2);
    expect(report.previous?.review_qa).toEqual([1, 3]);
    const model = { ...run, labels };
    verifyReceipt(data, items, data.cases_sha256, model);
    for (const bad of [[0], [1, 1], [4], [2, 1]]) {
        expect(() =>
            verifyReceipt(
                { ...data, review_qa: bad },
                items,
                data.cases_sha256,
                model,
            ),
        ).toThrow();
    }
    const h = connectHarness(createHarness());
    h.route = async () => h.response(200, data);
    const view = await render(Evaluation, {
        props: { run: model, disabled: false },
        context: studioContext(h.studio),
    });
    await upload(
        "prompt,expected\n" +
            items.map((q) => q.prompt + "," + q.expected).join("\n"),
    );
    await button("Score 3 cases").click();
    const warning = view.getByText(/All rows count toward the score/);
    await expect.element(warning).toBeVisible();
    await expect.element(warning).toHaveTextContent(/Review\s+1\s+order/);
    await expect.element(view.getByText(/2 of 3 correct/)).toBeVisible();
});
