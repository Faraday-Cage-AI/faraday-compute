import "../../../routes/layout.css";
import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import Lab from "./local-lora.svelte";
import {
    combine,
    overlap,
    readTrainingFile,
    trainingDigest,
} from "./local-additions.ts";
import { caseDigest } from "./local-evaluation.ts";
import { modelChoice } from "./local-choice.ts";
import type { Trial } from "./local-lora.ts";

afterEach(() => vi.unstubAllGlobals());
const ds = "a".repeat(64);
const endpoint = "/v1/local-lora/datasets/" + ds;
const dev = "b".repeat(64);
const id = "991a9bec-a857-4258-bbed-9b167902f16a";
const adapter = "c".repeat(64);
const labels = ["B04", "S08"];
const score = { correct: 0, false_releases: 0, p50_ms: 2, p95_ms: 2 };
const trial: Trial = {
    ready: true,
    can_predict: true,
    sample: [],
    coverage: labels.map((label) => ({ label, train: 8, dev: 1 })),
    recipe: {
        train: 16,
        cases: 1,
        steps: 36,
        epochs: 6,
        rank: 8,
        max_seconds: 600,
        label_count: 2,
        dataset_id: ds,
        test_reserved: 2,
        split: "dev",
        audit_sha256: dev,
    },
    recipe_sha256: "d".repeat(64),
    attempt: {
        run_id: id,
        status: "completed",
        started_at: "2026-09-01T00:00:00Z",
        seconds: 24,
    },
    progress: null,
    result_id: id,
    result: {
        adapter_sha256: adapter,
        labels,
        base: score,
        tuned: score,
        train_seconds: 11,
        rows: [
            {
                order: "Old request",
                expected: "S08",
                base: "B04",
                tuned: "B04",
                base_ms: 2,
                tuned_ms: 2,
            },
        ],
    },
};
const point = { prompt: "Send my order today", expected: "S08" };
const one = { prompt: "My bill is paid. Where is the van?", label: "S08" };
const button = (name: string | RegExp) =>
    page.getByRole("button", { name, exact: typeof name === "string" });
const approve = () =>
    page.getByRole("checkbox", { name: /I reviewed these examples/ }).click();

it("combines independent inputs and rejects contacts, duplicates and oversized combinations", async () => {
    const group = combine("Paid\nRepaired", "When?\nWhere?", "S08", 4);
    expect(group.map((x) => x.prompt)).toEqual([
        "Paid When?",
        "Paid Where?",
        "Repaired When?",
        "Repaired Where?",
    ]);
    expect(combine("", "When?", "S08", 1)).toEqual([
        { prompt: "When?", label: "S08" },
    ]);
    expect(() => combine("one\ntwo", "first\nsecond", "S08", 3)).toThrow(
        /Too many/,
    );
    expect(() => combine("", "test@example.com", "S08", 3)).toThrow(/contact/);
    expect(() =>
        readTrainingFile("prompt,label\ncheck,other", "file.csv", labels),
    ).toThrow(/original training/);
    expect(
        readTrainingFile(
            "prompt,label,unused\ncheck,B04,test@example.com",
            "file.csv",
            labels,
        ),
    ).toEqual([{ prompt: "check", label: "B04" }]);
    expect(
        overlap(group, [{ prompt: "PAID   when?", expected: "B04" }]),
    ).toContain("evaluation");
    expect(overlap([one, one])).toContain("repeats");
    expect(() =>
        combine("Billing is done.", point.prompt, "S08", 2, [point]),
    ).toThrow(/evaluation/);
    expect(
        await trainingDigest([one], [{ label: "S08", name: "Shipping" }]),
    ).toEqual(await caseDigest([{ prompt: one.prompt, expected: "Shipping" }]));
});

it("uses explicit training fields when a file also contains evaluation and prediction columns", () => {
    expect(
        readTrainingFile(
            "question,expected,prompt,label\nold,B04,new,S08",
            "file.csv",
            labels,
        ),
    ).toEqual([{ prompt: "new", label: "S08" }]);
    expect(() =>
        readTrainingFile("prompt,expected\nold,B04", "file.csv", labels),
    ).toThrow(/label column/);
    expect(() =>
        readTrainingFile("prompt,Label,label\nnew,B04,S08", "file.csv", labels),
    ).toThrow();
});
async function show(mode: "normal" | "tamper" | "overlap" | "full" = "normal") {
    const h = connectHarness(createHarness());
    const digest = await trainingDigest([one]);
    const cases = await caseDigest([point]);
    const submit = {
        ...trial,
        recipe: {
            ...trial.recipe,
            train: 17,
            added_examples: {
                count: 1,
                examples_sha256: mode === "tamper" ? "0".repeat(64) : digest,
                index_sha256: "2".repeat(64),
            },
        },
        recipe_sha256: "1".repeat(64),
    };
    let current =
        mode === "full"
            ? { ...trial, recipe: { ...trial.recipe, train: 300 } }
            : trial;
    const posts: { path: string; body: Record<string, unknown> }[] = [];
    h.route = async (path, options) => {
        if (options.method !== "POST") return h.response(200, current);
        const body = JSON.parse(String(options.body));
        posts.push({ path, body });
        if (path === endpoint + "/preview") {
            if (mode === "overlap")
                return h.response(409, {
                    detail: "Training example 1 repeats a saved input.",
                });
            return h.response(200, submit);
        }
        if (path === endpoint) {
            current = {
                ...(mode === "full" ? current : submit),
                attempt: { ...trial.attempt!, run_id: body.run_id },
                result_id: body.run_id,
            };
            return h.response(202, current);
        }
        if (path === endpoint + "/" + current.result_id + "/evaluate") {
            const before = current.result_id === id;
            return h.response(200, {
                dataset_id: ds,
                run_id: current.result_id,
                adapter_sha256: adapter,
                provider_requests: 0,
                retained: false,
                seconds: 3,
                cases_sha256: cases,
                predictions: [
                    {
                        base: { label: "B04", ms: 100 },
                        tuned: { label: before ? "B04" : "S08", ms: 115 },
                    },
                ],
                scores: {
                    base_correct: 0,
                    tuned_correct: before ? 0 : 1,
                    regressions: 0,
                    fixed: before ? 0 : 1,
                },
            });
        }
        return h.normal(path);
    };
    const view = await render(Lab, {
        props: { dataset: ds, dev },
        context: studioContext(h.studio),
    });
    await expect.element(button("Train again")).toBeVisible();
    return { posts, view };
}

it("reviews a miss, pins a new example and compares the same cases in the open view", async () => {
    const { view, posts } = await show();
    await page
        .getByLabelText("Evaluation file")
        .upload(
            new File(["prompt,expected\n" + point.prompt + ",S08"], "file.csv"),
        );
    await button("Score 1 case").click();
    await button(/Add examples for S08/).click();
    await expect
        .element(page.getByRole("combobox", { name: "Correct label" }))
        .toHaveValue("S08");
    const requests = page.getByRole("textbox", { name: /New requests/ });
    await requests.fill(point.prompt.toUpperCase());
    await button("Add to review").click();
    await expect.element(view.getByText(/is in your evaluation/)).toBeVisible();
    await requests.fill("Where is the van?");
    await page
        .getByRole("textbox", { name: /Optional context/ })
        .fill("My bill is paid.");
    await button("Add to review").click();
    await expect.element(button("Train with examples")).toBeDisabled();
    expect(posts).toHaveLength(1);
    await approve();
    await button("Train with examples").click();
    await expect.element(button("Score the same 1 case")).toBeVisible();
    expect(posts).toHaveLength(3);
    expect(posts[1]).toEqual({
        path: endpoint + "/preview",
        body: { examples: [one], label_names: null },
    });
    expect(posts[2].body).toMatchObject({
        examples: [one],
        approved: true,
        previous_id: id,
        recipe_sha256: "1".repeat(64),
    });
    await button("Score the same 1 case").click();
    await expect.element(button("Saved scores")).toBeVisible();
    await expect
        .element(
            view.getByText("Compared with the last file scored in this view."),
        )
        .toBeVisible();
    expect(posts[3].body).toEqual(posts[0].body);
    expect(posts[3].path).not.toEqual(posts[0].path);
    await button("Clear file").click();
    expect(button("Score the same 1 case").query()).toBeNull();
});

it.each(["overlap", "tamper"] as const)(
    "blocks the training write after a %s preview",
    async (mode) => {
        const { view, posts } = await show(mode);
        await view
            .getByText("Add training examples", { exact: false })
            .first()
            .click();
        await page
            .getByLabelText("Extra training file")
            .upload(new File([JSON.stringify([one])], "rows.json"));
        await approve();
        await button("Train with examples").click();
        await expect.element(view.getByRole("alert")).toBeVisible();
        expect(posts).toHaveLength(1);
        expect(posts[0].path).toBe(endpoint + "/preview");
    },
);

it("reuses scored cases on a full dataset without offering extra training rows", async () => {
    const { posts } = await show("full");
    await page
        .getByLabelText("Evaluation file")
        .upload(
            new File(["prompt,expected\n" + point.prompt + ",S08"], "file.csv"),
        );
    await button("Score 1 case").click();
    await expect.element(button("Save scores")).toBeVisible();
    expect(button(/Add examples for/).query()).toBeNull();
    await button("Train again").click();
    await button("Score the same 1 case").click();
    await expect.element(button("Saved scores")).toBeVisible();
    expect(posts[2].body).toEqual(posts[0].body);
    expect(posts[1].body).not.toHaveProperty("examples");
});

const early = "ab9a9bec-a857-4258-bbed-9b167902f16a";
const fresh = "f".repeat(64);
function withPair(newer = false): Trial {
    const previous = {
        run_id: early,
        adapter_sha256: fresh,
        recipe_sha256: "2".repeat(64),
        named: false,
        tuned: { ...score, correct: 1 },
        fixed: 0,
        regressions: 1,
    };
    return {
        ...trial,
        review: {
            active_id: newer ? id : early,
            alternative_id: newer ? early : id,
            sha256: (newer ? "1" : "2").repeat(64),
        },
        result: {
            ...trial.result!,
            previous,
            rows: [
                {
                    ...trial.result!.rows[0],
                    expected: "S08",
                    tuned: "B04",
                    previous: "S08",
                    previous_ms: 1,
                },
            ],
        },
    };
}

async function choose(mode: "ok" | "mismatch" | "error" = "ok") {
    const h = connectHarness(createHarness());
    let state = withPair();
    const posts: { path: string; body: Record<string, unknown> }[] = [];
    h.route = async (path, options) => {
        if (options.method !== "POST") return h.response(200, state);
        const body = JSON.parse(String(options.body));
        posts.push({ path, body });
        if (path.endsWith("/select")) {
            if (mode === "error")
                return h.response(409, { detail: "Refresh the comparison." });
            if (mode === "ok") state = withPair(state.review!.active_id !== id);
            return h.response(200, state);
        }
        if (path.endsWith("/predict")) {
            const earlier = state.review?.active_id === early;
            return h.response(200, {
                dataset_id: ds,
                run_id: state.review?.active_id,
                adapter_sha256: earlier ? fresh : adapter,
                retained: false,
                provider_requests: 0,
                seconds: 1,
                base: { label: "B04", ms: 4 },
                tuned: { label: earlier ? "S08" : "B04", ms: 3 },
            });
        }
        return h.response(409, { detail: "Models changed." });
    };
    const view = await render(Lab, {
        props: { dataset: ds, dev },
        context: studioContext(h.studio),
    });
    await expect.element(button("Review switch")).toBeVisible();
    return { view, posts };
}

it("fits both models and the review controls inside a narrow dataset panel", async () => {
    await choose();
    const panel = button("Review switch")
        .element()
        .closest<HTMLElement>('section[aria-label="Local LoRA"]')!;
    panel.style.width = "250px";
    await button("Review switch").click();
    await expect.element(button("Use new model")).toBeVisible();
    expect(panel.scrollWidth).toBeLessThanOrEqual(panel.clientWidth + 1);
});

it("keeps current predictions, then checks the regression and makes the switch reversible", async () => {
    const { posts, view } = await choose();
    const field = () => page.getByRole("textbox", { name: /Try a new input/ });
    await field().fill("Which freight company?");
    await button("Compare predictions").click();
    await expect
        .element(view.getByText(/including model loading/))
        .toBeVisible();
    expect(posts[0].path).toBe(endpoint + "/" + early + "/predict");
    expect(posts[0].body.adapter_sha256).toBe(fresh);
    await button("Review switch").click();
    await expect
        .element(page.getByRole("list", { name: "Cases that would regress" }))
        .toHaveTextContent("Old request");
    await expect.element(button("Use new model")).toBeDisabled();
    await page
        .getByRole("checkbox", { name: "I reviewed this regression." })
        .click();
    await button("Use new model").click();
    await expect.element(button("Review rollback")).toBeVisible();
    expect(posts[1]).toEqual({
        path: endpoint + "/" + id + "/select",
        body: { approved: true, regressions: 1, review_sha256: "2".repeat(64) },
    });
    await expect.element(field()).toHaveValue("");
    await field().fill("Which freight company?");
    await button("Compare predictions").click();
    await expect
        .element(view.getByText(/including model loading/))
        .toBeVisible();
    expect(posts[2].path).toBe(endpoint + "/" + id + "/predict");
    await button("Review rollback").click();
    await button("Restore earlier model").click();
    await expect.element(button("Review switch")).toBeVisible();
    expect(posts[3]).toEqual({
        path: endpoint + "/" + early + "/select",
        body: { approved: true, regressions: 0, review_sha256: "1".repeat(64) },
    });
});

it("requires approval for replacing the specific inactive export", async () => {
    const { posts } = await choose();
    await expect.element(button("Train again")).toBeDisabled();
    await page
        .getByRole("checkbox", { name: /replace only the inactive/ })
        .click();
    await button("Train again").click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Models changed");
    expect(posts[0].body).toMatchObject({
        replace_id: id,
        compare_to: "2".repeat(64),
    });
});

for (const mode of ["error", "mismatch"] as const) {
    it("does not confirm a switch on " + mode, async () => {
        const { posts } = await choose(mode);
        await button("Review switch").click();
        await page
            .getByRole("checkbox", { name: /I reviewed this regression/ })
            .click();
        await button("Use new model").click();
        await expect.element(button("Refresh run")).toBeVisible();
        expect(posts).toHaveLength(1);
        expect(button("Review rollback").query()).toBeNull();
    });
}

it("rejects a claimed review if the two run IDs or row counts disagree", () => {
    const test = withPair();
    expect(modelChoice(test)?.losses).toHaveLength(1);
    test.result!.rows[0].previous = "B04";
    expect(() => modelChoice(test)).toThrow();
    const invalid = withPair();
    invalid.review!.active_id = id;
    expect(() => modelChoice(invalid)).toThrow();
});
