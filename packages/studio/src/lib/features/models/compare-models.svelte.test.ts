import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import {
    sagemakerCatalog,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
} from "#lib/test/studio-harness.ts";
import CompareModels from "./compare-models.svelte";
import {
    openModelComparison,
    openInventoryComparison,
    openDatasetCheckpoints,
    type Comparison,
} from "./comparison.ts";
import { trainedModel } from "./testing/fixtures.ts";

const a = trainedModel("a");
const b = { ...trainedModel("b"), model_sha256: "d".repeat(64) };
const c = { ...trainedModel("c"), model_sha256: "e".repeat(64) };
const choose = page.getByRole("combobox", { name: "Candidate" });
const root = "/v1/trained-models";
const prefix = `${root}/${a.id}/compare/`;
const bPath = `${prefix}${b.id}?latest=false&include_compute=true&include_charges=true&include_settings=true`;
function report(verified = true): Comparison {
    const side = (m: typeof a) => ({
        run_id: m.id,
        evaluation_run_id: m.id,
        model_sha256: m.model_sha256!,
        test_sha256: "7".repeat(64),
        grader_sha256: verified ? "2".repeat(64) : null,
        metric: "exact_match",
        settings_sha256: "3".repeat(64),
        gate_passed: m.id === a.id,
        latency_unit: "case" as const,
        has_recheck: false,
        receipt_verified: verified,
        scores: {
            passed: m.id === a.id ? 4 : 3,
            total: 4,
            errors: 0,
            p50_ms: 20,
            p95_ms: 90,
            estimated_usd_per_correct: m.id === a.id ? "0.000042" : null,
        },
    });
    return {
        baseline: side(a),
        candidate: side(b),
        latest: false,
        reasons: verified ? [] : ["missing_grader"],
        difference: verified
            ? {
                  p50_ms: 0,
                  p95_ms: 0,
                  accuracy_points: -25,
                  estimated_usd_per_correct: null,
              }
            : null,
    };
}

function show(
    route: (url: string) => Response | Promise<Response> | undefined,
    dataset?: string,
    picked?: string[],
) {
    const h = connectHarness(createHarness());
    h.studio.managed.catalog = sagemakerCatalog();
    h.route = async (url) => {
        const custom = route(url);
        if (custom) return custom;
        if (url === root + "?kind=causal-lm&limit=50")
            return response(200, {
                items: [a, b, c],
                errors: [],
                filters: { kind: "causal-lm" },
                next_cursor: null,
            });
        if (url === root + "/" + a.id) return response(200, a);
        return h.normal(url);
    };
    if (dataset) {
        h.studio.modelInventory.query = "unrelated";
        h.studio.modelInventory.filters = { owner: "mine" };
        openDatasetCheckpoints(
            h.studio,
            dataset,
            picked ? { id: picked[0], candidate: picked[1] } : undefined,
        );
    } else if (picked) openInventoryComparison(h.studio, picked);
    else openModelComparison(h.studio, a.id);
    render(CompareModels, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });
    return h;
}

it("compares saved scores, keeps unknown cost distinct from zero, and swaps directions", async () => {
    const first = report(),
        reverse = report();
    [reverse.baseline, reverse.candidate] = [first.candidate, first.baseline];
    reverse.difference!.accuracy_points = 25;
    const h = show((url) =>
        url === bPath
            ? response(200, first)
            : url ===
                `${root}/${b.id}/compare/${a.id}?latest=false&include_compute=true&include_charges=true&include_settings=true`
              ? response(200, reverse)
              : undefined,
    );
    await choose.selectOptions(b.id);
    await expect.element(page.getByText("-25 pp")).toBeVisible();
    for (const side of ["baseline", "candidate"]) {
        await expect
            .element(
                page.getByRole("button", {
                    name: "View run for " + side,
                    exact: true,
                }),
            )
            .toBeVisible();
    }
    await expect
        .element(page.getByRole("table").getByText("$0.000042"))
        .toBeVisible();
    await expect
        .element(page.getByText("3 / 4", { exact: false }))
        .toBeVisible();
    await page.getByRole("button", { name: "Swap models" }).click();
    await expect.element(page.getByText("+25 pp")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

const limits: NonNullable<Comparison["baseline"]["settings"]> = {
    metric: "exact_match",
    min_score: 0.9,
    max_tokens: 256,
    max_samples: 14,
    request_timeout_seconds: 30,
};
const stricter = { ...limits, max_tokens: 32, min_score: 1 };
const mismatch = () =>
    page.getByRole("table", { name: "Different evaluation settings" });

it("explains why rechecking the unscored pair cannot align their limits", async () => {
    const data = report();
    data.baseline.settings = limits;
    data.candidate.settings = stricter;
    data.candidate.settings_sha256 = "8".repeat(64);
    data.baseline.scores = data.candidate.scores = null;
    data.baseline.gate_passed = data.candidate.gate_passed = null;
    data.baseline.receipt_verified = data.candidate.receipt_verified = false;
    data.reasons = [
        "missing_scores",
        "different_settings",
        "unverified_receipt",
    ];
    data.difference = null;
    const h = show((url) => (url === bPath ? response(200, data) : undefined));
    await choose.selectOptions(b.id);
    await expect.element(mismatch()).toBeVisible();
    const rows = mismatch().getByRole("row");
    await expect
        .element(rows.nth(1))
        .toHaveTextContent(/Requested score.*90%.*100%/);
    await expect
        .element(rows.nth(2))
        .toHaveTextContent(/Output token limit.*256.*32/);
    expect(rows.elements()).toHaveLength(3);
    await expect
        .element(page.getByText(/Rechecks keep the original request/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("distinguishes raw order policy from the requested score", async () => {
    const data = report();
    data.baseline.settings = limits;
    data.baseline.raw_order_minimum = 0.95;
    data.candidate.settings = limits;
    data.candidate.raw_order_minimum = 1;
    data.candidate.settings_sha256 = "8".repeat(64);
    data.reasons = ["different_settings"];
    data.difference = null;
    show((url) => (url === bPath ? response(200, data) : undefined));
    await choose.selectOptions(b.id);
    await expect
        .element(mismatch())
        .toHaveTextContent(
            /90% · 95% required for orders.*90% · 100% required for orders/,
        );
});

it("reports Harbor limits in model requests", async () => {
    const data = report();
    data.baseline.settings = limits;
    data.candidate.settings = { ...limits, max_samples: 5 };
    data.baseline.latency_unit = data.candidate.latency_unit = "model_request";
    data.candidate.settings_sha256 = "8".repeat(64);
    data.reasons = ["different_settings"];
    data.difference = null;
    show((url) => (url === bPath ? response(200, data) : undefined));
    await choose.selectOptions(b.id);
    await expect
        .element(mismatch())
        .toHaveTextContent(/14 requests.*5 requests/);
});

it.each([
    stricter,
    { ...limits, max_samples: 0 },
    { ...limits, min_score: 1.2 },
])(
    "rejects a claimed ranking with inconsistent settings %o",
    async (settings) => {
        const data = report();
        data.baseline.settings = limits;
        data.candidate.settings = settings;
        const h = show((url) =>
            url === bPath ? response(200, data) : undefined,
        );
        await choose.selectOptions(b.id);
        await expect
            .element(page.getByText(/saved results couldn’t be verified/))
            .toBeVisible();
        await expect.element(page.getByText("-25 pp")).not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

function record(side: Comparison["candidate"], total: string, unit: string) {
    side.scores!.serving_charge = {
        run_id: side.evaluation_run_id,
        scope: "evaluation",
        status: "recorded",
        held_usd: "0.000000",
        recorded_charge_usd: total,
        revision: 2,
    };
    side.scores!.recorded_usd_per_correct = unit;
}

it("separates a corrected charge from timed estimates and a confirmed zero", async () => {
    const result = report();
    record(result.baseline, "0.120000", "0.03000000000");
    record(result.candidate, "0.000000", "0.00000000000");
    result.difference!.recorded_usd_per_correct = "-0.03000000000";
    show((url) => (url === bPath ? response(200, result) : undefined));
    await choose.selectOptions(b.id);
    const row = page.getByRole("row").filter({ hasText: "Recorded / correct" });
    await expect.element(row).toHaveTextContent("-$0.03");
    await expect.element(row).toHaveTextContent("$0.00");
    await page.getByText("Evaluation details").click();
    await expect
        .element(page.getByText("Evaluation · $0.12 recorded · Revision 2"))
        .toBeVisible();
});

it("keeps reservations and shared traffic out of price changes", async () => {
    const result = report();
    result.baseline.scores!.serving_charge = {
        run_id: a.id,
        status: "needs_evidence",
        scope: "evaluation",
        revision: 0,
        held_usd: "0.050000",
        recorded_charge_usd: null,
    };
    result.candidate.scores!.serving_charge = {
        run_id: b.id,
        status: "recorded",
        scope: "session",
        revision: 1,
        held_usd: "0.000000",
        recorded_charge_usd: "0.002300",
    };
    result.difference!.recorded_usd_per_correct = null;
    show((url) => (url === bPath ? response(200, result) : undefined));
    await choose.selectOptions(b.id);
    await expect.element(page.getByText("Charge pending")).toBeVisible();
    await expect.element(page.getByText("Session total only")).toBeVisible();
    await page.getByText("Evaluation details").click();
    await expect.element(page.getByText("$0.05 reserved")).toBeVisible();
    await expect
        .element(
            page.getByText(
                /Entire session, including any inference · \$0.0023 recorded/,
            ),
        )
        .toBeVisible();
});

it("sorts recorded charges without treating an unpriced evaluation as free", async () => {
    await page.viewport(320, 760);
    const data = three();
    const [first, second] = data.rows;
    record(first.candidate, "0.010000", "0.00500000000");
    first.difference!.recorded_usd_per_correct = null;
    second.candidate.scores!.serving_charge = {
        run_id: b.id,
        status: "needs_cleanup",
        scope: "evaluation",
        revision: 0,
        held_usd: "0.050000",
        recorded_charge_usd: null,
    };
    const h = show(
        (url) =>
            url === byDataset
                ? group()
                : url === multiPath
                  ? response(200, data)
                  : undefined,
        dataset,
    );
    const row = page.getByRole("table").getByRole("row").nth(2);
    await expect.element(row).toHaveTextContent("Cleanup pending");
    await page
        .getByRole("combobox", { name: "Sort by" })
        .selectOptions("recorded_usd_per_correct");
    await expect.element(row).toHaveTextContent("$0.005");
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        innerWidth,
    );
    expect(h.calls.map((x) => x.path)).toEqual([byDataset, multiPath]);
});

it("separates timed cost, the signed startup-inclusive change and the startup share", async () => {
    const result = report();
    const timed = "estimated_usd_per_correct";
    const combined = "estimated_usd_per_correct_with_startup";
    result.baseline.customer_compute = {
        owner: "customer",
        workspace: "home",
        provider: "aws",
        reference_suffix: "7412",
    };
    result.baseline.scores![combined] = "0.000084";
    result.candidate.scores![timed] = "0.00003";
    result.candidate.scores![combined] = "0.00012";
    result.difference![timed] = "-0.000012";
    result.difference![combined] = "0.000036";
    const h = show((url) =>
        url === bPath ? response(200, result) : undefined,
    );
    await choose.selectOptions(b.id);
    await expect.element(page.getByText("-$0.000012")).toBeVisible();
    await expect
        .element(page.getByText(/AWS SageMaker · Account ending in 7412/))
        .toBeVisible();
    await expect.element(page.getByText("+$0.000036")).toBeVisible();
    await page.getByText("Evaluation details").click();
    await expect
        .element(page.getByText("Startup share of test cost · 50%"))
        .toBeVisible();
    await expect
        .element(page.getByText("Startup share of test cost · 75%"))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps legacy scores unranked and opens only the eligible model's quote", async () => {
    const h = show((url) =>
        url === bPath ? response(200, report(false)) : undefined,
    );
    await choose.selectOptions(b.id);
    await expect
        .element(page.getByText("A grader version was never recorded."))
        .toBeVisible();
    await expect
        .element(page.getByText("Change", { exact: true }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Review cost · Candidate" }))
        .not.toBeInTheDocument();
    expect(h.studio.form).toBeNull();
    await page.getByRole("button", { name: "Review cost · Baseline" }).click();
    await expect
        .poll(() =>
            h.calls.some((x) =>
                x.path.startsWith(`/v1/managed-runs/${a.id}/serve?`),
            ),
        )
        .toBe(true);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("never replaces an access denial with a delayed result", async () => {
    const old = deferred<Response>();
    const h = show((url) =>
        url === bPath
            ? old.wait()
            : url.startsWith(prefix)
              ? response(409, { detail: "Access withdrawn" })
              : undefined,
    );
    await choose.selectOptions(b.id);
    await expect.poll(() => old.requested).toBe(true);
    await choose.selectOptions(c.id);
    await expect.element(page.getByRole("alert")).toBeVisible();
    old.resolve(response(200, report()));
    await expect.element(page.getByRole("alert")).toBeVisible();
    await expect.element(page.getByRole("table")).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("shows a newer evaluation separately and keeps the original available", async () => {
    const first = report(false),
        current = report();
    first.baseline.has_recheck = current.baseline.has_recheck = true;
    current.latest = true;
    current.baseline.evaluation_run_id = "f".repeat(32);
    const h = show((url) =>
        url.startsWith(prefix)
            ? response(200, url === bPath ? first : current)
            : undefined,
    );
    await choose.selectOptions(b.id);
    await page.getByRole("button", { name: "Use latest rechecks" }).click();
    await expect.element(page.getByText("-25 pp")).toBeVisible();
    await expect
        .element(page.getByText("Recheck", { exact: true }))
        .toBeVisible();
    await page.getByRole("button", { name: "Show originals" }).click();
    await expect
        .element(page.getByText("Results can’t be ranked"))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each(["receipt", "grader", "accuracy"])(
    "rejects a change with invalid %s evidence",
    async (field) => {
        const invalid = report();
        if (field === "receipt") invalid.candidate.receipt_verified = false;
        if (field === "grader")
            invalid.candidate.grader_sha256 = "b".repeat(64);
        if (field === "accuracy") invalid.difference!.accuracy_points = 50;
        const h = show((url) =>
            url === bPath ? response(200, invalid) : undefined,
        );
        await choose.selectOptions(b.id);
        await expect.element(page.getByRole("alert")).toBeVisible();
        await expect.element(page.getByRole("table")).not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

const checkpoint = {
    ...a,
    base_sha256: b.model_sha256,
    evaluation: { ...a.evaluation!, dataset_sha256: "7".repeat(64) },
};
const basePath = `${prefix}base?latest=true&include_compute=true&include_charges=true&include_settings=true`;
const checkPath = `/v1/managed-runs/${a.id}/recheck`;
const checkButton = page.getByRole("button", { name: "Review base check" });
const startButton = page.getByRole("button", { name: "Start evaluation" });
function baseReply(scored: boolean) {
    const scores = report();
    const pair = {
        ...scores,
        baseline: scores.candidate,
        candidate: scores.baseline,
        latest: true,
        difference: { ...scores.difference!, accuracy_points: 25 },
    };
    return {
        run_id: a.id,
        base_sha256: b.model_sha256,
        checkpoint_sha256: a.model_sha256,
        test_sha256: "7".repeat(64),
        latest: true,
        comparison: scored ? pair : null,
    };
}
const payer = {
    owner: "customer",
    workspace: "home",
    provider: "aws",
    reference_suffix: "8123",
} as const;
function checkQuote(
    target: "base" | "checkpoint",
    mismatch = false,
    customer = false,
    patch: Record<string, unknown> = {},
) {
    return response(200, {
        run_id: a.id,
        base_sha256: b.model_sha256,
        checkpoint_sha256: a.model_sha256,
        test_sha256: (mismatch ? "9" : "7").repeat(64),
        ...(customer
            ? { customer_compute: payer, profile_sha256: "d".repeat(64) }
            : {}),
        artifact_sha256: a.artifact_sha256,
        ...(patch.action === "blocked" ? {} : { quote_sha256: "4".repeat(64) }),
        serving_seconds: 900,
        serving_requests: 0,
        cleanup_seconds: 1800,
        target,
        max_samples: 4,
        max_serving_usd: "1.136250",
        ...patch,
    });
}
function pairScreen(deferredCheck?: ReturnType<typeof deferred<Response>>) {
    const h = show((url) => {
        if (url === root + "?kind=causal-lm&limit=50")
            return response(200, {
                items: [checkpoint, b, c],
                errors: [],
                filters: { kind: "causal-lm" },
                next_cursor: null,
            });
        if (url === bPath) return response(200, report(false));
        if (
            url ===
            checkPath +
                "?target=checkpoint&serving_seconds=900&include_blocked=true"
        )
            return deferredCheck
                ? deferredCheck.wait()
                : checkQuote("checkpoint");
        if (url === checkPath) {
            const posted = JSON.parse(
                String(writesOf(h.calls)[0].options.body),
            );
            return response(202, {
                id: posted.id.replaceAll("-", ""),
                revision: 1,
                progress: {},
                compute: [],
                serving_from: a.id,
                phase: "queued",
                evaluation_only: "checkpoint",
                request: { serving_requests: 0 },
            });
        }
        return undefined;
    });
    h.studio.managed.catalog = sagemakerCatalog({
        evaluation_only: { base: false, checkpoint: true },
    });
    return h;
}

const checkBaseline = page.getByRole("button", {
    name: "Review evaluation · Baseline",
});
it("offers an evaluation-only quote without a base worker or opening an inference session", async () => {
    const h = pairScreen();
    await choose.selectOptions(b.id);
    await expect.element(checkBaseline).toBeVisible();
    await expect
        .element(
            page.getByRole("button", { name: "Review evaluation · Candidate" }),
        )
        .not.toBeInTheDocument();
    expect(h.calls.some((x) => x.path.includes("/recheck"))).toBe(false);
    await checkBaseline.click();
    await expect
        .element(page.getByText("Baseline · owned-a · tiny"))
        .toBeVisible();
    await expect
        .element(page.getByText("$1.136250 maximum hold", { exact: false }))
        .toBeVisible();
    await page.getByRole("button", { name: "Cancel" }).click();
    expect(writesOf(h.calls)).toHaveLength(0);
    await checkBaseline.click();
    await startButton.click();
    await expect.poll(() => h.studio.detail?.key).toMatch(/^managed-run:/);
    const writes = writesOf(h.calls);
    expect(writes).toHaveLength(1);
    expect(writes[0].path).toBe(checkPath);
    expect(JSON.parse(String(writes[0].options.body))).toEqual({
        id: expect.any(String),
        target: "checkpoint",
        serving_seconds: 900,
        max_serving_usd: "1.136250",
        quote_sha256: "4".repeat(64),
    });
    expect(h.calls.some((x) => x.path.includes("/serve"))).toBe(false);
});
it("drops a late quote when the checkpoint selection changes", async () => {
    const late = deferred<Response>();
    const h = pairScreen(late);
    await choose.selectOptions(b.id);
    await checkBaseline.click();
    await expect.element(page.getByText("Checking cost…")).toBeVisible();
    await choose.selectOptions("");
    late.resolve(checkQuote("checkpoint"));
    await choose.selectOptions(b.id);
    await expect.element(checkBaseline).toBeVisible();
    await expect.element(startButton).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

function baseScreen(
    scored = false,
    approved = true,
    mismatch = false,
    customer = false,
    offer?: (seconds: number) => Response,
) {
    const h = show((url) => {
        if (url === root + "?kind=causal-lm&limit=50")
            return response(200, {
                items: [checkpoint, b],
                errors: [],
                filters: { kind: "causal-lm" },
                next_cursor: null,
            });
        if (url === basePath) return response(200, baseReply(scored));
        if (offer && url.startsWith(checkPath + "?target=base&"))
            return offer(
                Number(
                    new URLSearchParams(url.split("?")[1]).get(
                        "serving_seconds",
                    ),
                ),
            );
        if (
            url ===
            checkPath + "?target=base&serving_seconds=900&include_blocked=true"
        )
            return checkQuote("base", mismatch, customer);
        if (url === checkPath) {
            const posted = JSON.parse(
                String(writesOf(h.calls)[0].options.body),
            );
            return response(202, {
                id: posted.id.replaceAll("-", ""),
                revision: 1,
                progress: {},
                compute: [],
                serving_from: a.id,
                phase: "queued",
                evaluation_only: "base",
                request: { serving_requests: 0 },
            });
        }
        return undefined;
    });
    h.studio.managed.catalog = sagemakerCatalog({
        evaluation_only: { base: approved, checkpoint: true },
        ...(customer
            ? {
                  customer_compute: payer,
                  compute: { profile_sha256: "d".repeat(64) },
              }
            : {}),
    });
    return h;
}

const selectBase = () =>
    page.getByRole("button", { name: "Original base" }).click();

it("compares one checkpoint with its untuned base without buying a recheck", async () => {
    const h = baseScreen(true);
    await selectBase();
    await expect.element(page.getByText("+25 pp")).toBeVisible();
    await expect
        .element(page.getByRole("columnheader", { name: "Base" }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    expect(h.calls.some((x) => x.path.includes("/recheck"))).toBe(false);
});

it("shows an absent score and requires a separate confirmation of the exact hold", async () => {
    const h = baseScreen();
    await selectBase();
    await expect.element(page.getByText("No base score yet")).toBeVisible();
    await expect
        .element(page.getByText(/Choose two models/))
        .not.toBeInTheDocument();
    await checkButton.click();
    await expect
        .element(page.getByText("$1.136250 maximum hold", { exact: false }))
        .toBeVisible();
    await expect
        .element(page.getByText(/4 held-out cases.*extra 30m 00s/s))
        .toBeVisible();
    await page.getByRole("button", { name: "Cancel" }).click();
    expect(writesOf(h.calls)).toHaveLength(0);
    await checkButton.click();
    await startButton.click();
    await expect.poll(() => h.studio.detail?.key).toMatch(/^managed-run:/);
    const writes = writesOf(h.calls);
    expect(writes).toHaveLength(1);
    expect(writes[0].path).toBe(checkPath);
    expect(JSON.parse(String(writes[0].options.body))).toEqual({
        id: expect.any(String),
        target: "base",
        serving_seconds: 900,
        quote_sha256: "4".repeat(64),
        max_serving_usd: "1.136250",
    });
});

it("shows the paying account before buying an evaluation", async () => {
    const h = baseScreen(false, true, false, true);
    await selectBase();
    await checkButton.click();
    await expect
        .element(page.getByText("AWS SageMaker · Account ending in 8123"))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("blocks an estimate that names a different test file", async () => {
    const h = baseScreen(false, true, true);
    await selectBase();
    await checkButton.click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("The estimate changed.");
    await expect.element(startButton).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("explains an unavailable worker without showing a paid action", async () => {
    const h = baseScreen(false, false);
    await selectBase();
    await expect
        .element(
            page.getByText("This workspace needs an approved worker", {
                exact: false,
            }),
        )
        .toBeVisible();
    await expect.element(checkButton).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps latest scores selected when changing the checkpoint against its base", async () => {
    const other = {
        ...checkpoint,
        id: c.id,
        name: c.name,
        model_sha256: c.model_sha256,
    };
    const next = `${root}/${other.id}/compare/base?latest=true&include_compute=true&include_charges=true&include_settings=true`;
    const h = show((url) => {
        if (url === root + "?kind=causal-lm&limit=50")
            return response(200, {
                items: [checkpoint, other],
                errors: [],
                filters: { kind: "causal-lm" },
                next_cursor: null,
            });
        if (url === basePath) return response(200, baseReply(true));
        if (url === next)
            return response(200, {
                ...baseReply(false),
                run_id: other.id,
                checkpoint_sha256: other.model_sha256,
            });
        return undefined;
    });
    await selectBase();
    await expect.element(page.getByText("+25 pp")).toBeVisible();
    await page
        .getByRole("combobox", { name: "Checkpoint" })
        .selectOptions(other.id);
    await expect.element(page.getByText("No base score yet")).toBeVisible();
    expect(h.calls.at(-1)?.path).toBe(next);
    expect(writesOf(h.calls)).toHaveLength(0);
});

const dataset = "5".repeat(64);
const byDataset = root + "?dataset_id=" + dataset + "&kind=causal-lm&limit=50";
const source = { kind: "datasets", id: dataset, name: "orders" };
function filtered(items: unknown[], cursor: number | null = null) {
    return response(200, {
        items,
        errors: [],
        next_cursor: cursor,
        filters: { dataset_id: dataset, kind: "causal-lm" },
    });
}

it("opens the two saved checkpoints for one version with the older one as baseline", async () => {
    const h = show((url) => {
        if (url === byDataset)
            return filtered([
                { ...b, source },
                { ...a, source },
            ]);
        if (url === bPath) return response(200, report());
    }, dataset);
    await expect.element(page.getByText("-25 pp")).toBeVisible();
    await expect
        .element(page.getByRole("combobox", { name: "Baseline" }))
        .toHaveValue(a.id);
    await expect.element(choose).toHaveValue(b.id);
    expect(h.studio.modelInventory.query).toBe("unrelated");
    expect(h.studio.modelInventory.filters).toEqual({ owner: "mine" });
    expect(h.calls.map((c) => c.path)).toEqual([byDataset, bPath]);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps the two visible scores when a new checkpoint arrives before comparison", async () => {
    const h = show(
        (url) => {
            if (url === byDataset)
                return filtered([
                    { ...c, source },
                    { ...b, source },
                    { ...a, source },
                ]);
            if (url === bPath) return response(200, report());
        },
        dataset,
        [a.id, b.id],
    );
    await expect.element(page.getByText("-25 pp")).toBeVisible();
    await expect.element(choose).toHaveValue(b.id);
    expect(h.calls.map((c) => c.path)).toEqual([byDataset, bPath]);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps the selected dataset when paging and never guesses a pair on a partial page", async () => {
    const h = show((url) => {
        if (url === byDataset)
            return filtered(
                [
                    { ...b, source },
                    { ...c, source },
                ],
                6,
            );
        if (url === byDataset + "&before=6")
            return filtered([{ ...a, source }]);
        if (url === bPath) return response(200, report(false));
    }, dataset);
    await page.getByRole("button", { name: "Load more models" }).click();
    await page.getByRole("combobox", { name: "Baseline" }).selectOptions(a.id);
    expect(h.calls.some((c) => c.path.includes("/compare/"))).toBe(false);
    await choose.selectOptions(b.id);
    await expect
        .element(page.getByText("A grader version was never recorded."))
        .toBeVisible();
    await expect
        .element(page.getByText("Change", { exact: true }))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([
    "wrong version",
    "wrong kind",
    "no access",
    "old operator",
    "session",
])("clears the checkpoint list for %s", async (failure) => {
    const item = { ...a, source };
    const h = show((url) => {
        if (url !== byDataset) return;
        if (failure === "old operator")
            return response(200, {
                items: [item],
                errors: [],
                next_cursor: null,
                filters: { kind: "causal-lm" },
            });
        if (failure === "wrong version")
            item.source = { ...source, id: "b".repeat(64) };
        if (failure === "wrong kind")
            item.source = { ...source, kind: "environments" };
        if (failure === "no access") item.access = { allowed: false };
        if (failure === "session") item.serving_from = b.id;
        return filtered([item, { ...b, source }]);
    }, dataset);
    await expect.element(page.getByRole("alert")).toBeVisible();
    await expect.element(choose).toBeDisabled();
    expect(h.calls.map((c) => c.path)).toEqual([byDataset]);
});

it("reads the original base comparison for a single checkpoint without buying an evaluation", async () => {
    const path =
        prefix +
        "base?latest=false&include_compute=true&include_charges=true&include_settings=true";
    const h = show((url) => {
        if (url === byDataset) return filtered([{ ...checkpoint, source }]);
        if (url === path)
            return response(200, { ...baseReply(false), latest: false });
    }, dataset);
    await expect
        .element(page.getByText(/Original checkpoint · 4/))
        .toBeVisible();
    expect(h.calls.map((c) => c.path)).toEqual([byDataset, path]);
    expect(writesOf(h.calls)).toHaveLength(0);
});

const multiPath = `${root}/${a.id}/comparisons?candidate=${c.id}&candidate=${b.id}&latest=false&include_compute=true&include_charges=true&include_settings=true`;
function three(latest = false) {
    const first = report();
    first.baseline.has_recheck = true;
    if (latest) first.baseline.evaluation_run_id = "1".repeat(32);
    const other = report().candidate;
    other.run_id = other.evaluation_run_id = c.id;
    other.model_sha256 = c.model_sha256!;
    other.scores = {
        passed: 2,
        total: 4,
        errors: 0,
        p50_ms: 10,
        p95_ms: 35,
        estimated_usd_per_correct: "0.00004199999",
    };
    return {
        baseline: first.baseline,
        latest,
        rows: [
            {
                candidate: other,
                reasons: [] as string[],
                difference: {
                    accuracy_points: -50,
                    p50_ms: -10,
                    p95_ms: -55,
                    estimated_usd_per_correct: "-0.00000000001",
                } as Comparison["difference"],
            },
            {
                candidate: first.candidate,
                reasons: first.reasons,
                difference: first.difference,
            },
        ],
    };
}
const group = () => filtered([c, b, a].map((m) => ({ ...m, source })));
const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
it("compares the complete dataset once, sorts matched scores, and opens one pair", async () => {
    await page.viewport(320, 760);
    const h = show((url) => {
        if (url === byDataset) return group();
        if (url === multiPath) return response(200, three());
        if (url === multiPath.replace("false", "true"))
            return response(200, three(true));
        if (url === bPath) return response(200, report());
    }, dataset);
    const t = page.getByRole("table");
    const first = t.getByRole("row").nth(2);
    await expect.element(first).toHaveTextContent("owned-b");
    expect(h.calls.map((x) => x.path)).toEqual([byDataset, multiPath]);
    await expect.element(t).toHaveTextContent("$0.00004199999");
    await expect.element(t).toHaveTextContent("-50 pp");
    for (const field of ["estimated_usd_per_correct", "p95_ms", "p50_ms"]) {
        await page
            .getByRole("combobox", { name: "Sort by" })
            .selectOptions(field);
        await expect.element(first).toHaveTextContent("owned-c");
    }
    expect(h.calls.length).toBe(2);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        innerWidth,
    );
    await button("Use latest rechecks").click();
    await expect.element(t).toHaveTextContent("Recheck");
    await button("Show originals").click();
    await expect.element(t).not.toHaveTextContent("Recheck");
    await button("View pair for owned-b · tiny").click();
    await expect.element(page.getByText("-25 pp")).toBeVisible();
    expect(h.calls.at(-1)?.path).toBe(bPath);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each(["recorded", "unknown", "legacy"])(
    "sorts using per-correct cost with %s startup and keeps missing values last",
    async (state) => {
        await page.viewport(320, 760);
        const data = three();
        const [first, second] = data.rows;
        const timed = "estimated_usd_per_correct";
        const combined = "estimated_usd_per_correct_with_startup";
        data.baseline.scores![combined] = "0.000072";
        if (state !== "legacy") {
            first.candidate.scores![combined] =
                state === "unknown" ? null : "0.00007200001";
            first.difference![combined] =
                state === "unknown" ? null : "0.00000000001";
        }
        second.candidate.scores![timed] = "0.000045";
        second.candidate.scores![combined] = "0.000072";
        second.difference![timed] = "0.000003";
        second.difference![combined] = "0";
        const h = show(
            (url) =>
                url === byDataset
                    ? group()
                    : url === multiPath
                      ? response(200, data)
                      : undefined,
            dataset,
        );
        const table = page.getByRole("table");
        const row = table.getByRole("row").nth(2);
        const sort = page.getByRole("combobox", { name: "Sort by" });
        await sort.selectOptions(timed);
        await expect.element(row).toHaveTextContent("owned-c");
        await expect
            .element(row)
            .toHaveTextContent(state === "recorded" ? "$0.00007200001" : "—");
        await sort.selectOptions(combined);
        await expect.element(row).toHaveTextContent("owned-b");
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
            innerWidth,
        );
        expect(h.calls.map((x) => x.path)).toEqual([byDataset, multiPath]);
    },
);

it("identifies the changed limits for an excluded model on the dataset page", async () => {
    const data = three();
    data.baseline.settings = limits;
    data.rows[1].candidate.settings = limits;
    const other = data.rows[0];
    other.candidate.settings = {
        ...limits,
        max_samples: 7,
        request_timeout_seconds: 60,
    };
    other.candidate.settings_sha256 = "8".repeat(64);
    other.reasons = ["different_settings"];
    other.difference = null;
    const h = show(
        (url) =>
            url === byDataset
                ? group()
                : url === multiPath
                  ? response(200, data)
                  : undefined,
        dataset,
    );
    await expect.element(mismatch()).toBeVisible();
    await expect
        .element(mismatch())
        .toHaveTextContent(
            /Evaluation limit.*14 cases.*7 cases.*Request timeout.*30 s.*60 s/,
        );
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps unverifiable rows out of the table and clears the whole list on withdrawal", async () => {
    const data = three(),
        other = data.rows[0];
    other.candidate.grader_sha256 = null;
    other.reasons = ["missing_grader"];
    other.difference = null;
    let reads = 0;
    const h = show((url) => {
        if (url === byDataset) return group();
        if (url === multiPath)
            return ++reads === 1
                ? response(200, data)
                : response(409, { detail: "withdrawn" });
    }, dataset);
    await expect
        .element(page.getByText("A grader version was never recorded."))
        .toBeVisible();
    await expect
        .element(page.getByRole("table"))
        .not.toHaveTextContent("owned-c");
    await button("Refresh results").click();
    await expect.element(page.getByRole("alert")).toBeVisible();
    await expect.element(page.getByRole("table")).not.toBeInTheDocument();
    await expect.element(page.getByText(/owned-c/)).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([
    "price",
    "other workspace",
    "unmasked account",
    "startup change",
    "swapped charge",
    "missing revision",
    "reserved charge",
    "mismatched charge",
    "incorrect change",
    "mixed session",
    "startup below timed cost",
    "startup without rate",
    "time",
    "duplicate",
    "order",
    "missing",
    "zero",
    "outlier",
])("refuses a partial or inconsistent checkpoint table (%s)", async (issue) => {
    const data = three();
    const r = data.rows[0];
    if (issue === "price") r.difference!.estimated_usd_per_correct = "0";
    const combined = "estimated_usd_per_correct_with_startup";
    if (issue === "other workspace" || issue === "unmasked account") {
        r.candidate.customer_compute = {
            owner: "customer",
            provider: "aws",
            workspace:
                issue === "other workspace" ? "ws-" + "a".repeat(16) : "home",
            reference_suffix:
                issue === "unmasked account" ? "123456789012" : "0123",
        };
    }
    if (
        [
            "swapped charge",
            "missing revision",
            "reserved charge",
            "mismatched charge",
            "incorrect change",
            "mixed session",
        ].includes(issue)
    ) {
        record(data.baseline, "0.010000", "0.0025");
        record(r.candidate, "0.003000", "0.0015");
        r.difference!.recorded_usd_per_correct = "-0.001";
        const receipt = r.candidate.scores!.serving_charge!;
        if (issue === "swapped charge") receipt.run_id = a.id;
        if (issue === "missing revision") receipt.revision = 0;
        if (issue === "reserved charge") receipt.held_usd = "0.000001";
        if (issue === "mismatched charge")
            receipt.recorded_charge_usd = "0.002900";
        if (issue === "incorrect change")
            r.difference!.recorded_usd_per_correct = "0";
        if (issue === "mixed session") receipt.scope = "session";
    }
    if (issue === "startup change") {
        data.baseline.scores![combined] = "0.000072";
        r.candidate.scores![combined] = "0.00007199999";
        r.difference![combined] = "0";
    }
    if (issue === "startup below timed cost")
        r.candidate.scores![combined] = "0.00003";
    if (issue === "startup without rate")
        data.rows[1].candidate.scores![combined] = "0.00006";
    if (issue === "time") r.difference!.p95_ms = null;
    if (issue === "duplicate") data.rows[1] = r;
    if (issue === "order") data.rows.reverse();
    if (issue === "missing") data.rows.pop();
    if (issue === "zero") r.candidate.scores!.passed = 0;
    if (issue === "outlier") r.candidate.scores!.p95_ms = -5;
    show(
        (url) =>
            url === byDataset
                ? group()
                : url === multiPath
                  ? response(200, data)
                  : undefined,
        dataset,
    );
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Couldn’t verify");
    await expect.element(page.getByRole("table")).not.toBeInTheDocument();
});

it("changing the reference cancels a stale response even while rechecking", async () => {
    const waiting = deferred<Response>();
    const h = show((url) => {
        if (url === byDataset) return group();
        if (url === multiPath) return waiting.wait();
        if (url.includes("/comparisons?")) return response(503, {});
    }, dataset);
    await expect.poll(() => waiting.requested).toBe(true);
    await page.getByRole("combobox", { name: "Baseline" }).selectOptions(c.id);
    await expect.element(button("Retry comparison")).toBeVisible();
    waiting.resolve(response(200, three()));
    await expect.element(button("Retry comparison")).toBeVisible();
    expect(h.calls.at(-1)?.path).toBe(
        `${root}/${c.id}/comparisons?candidate=${a.id}&candidate=${b.id}&latest=false&include_compute=true&include_charges=true&include_settings=true`,
    );
    await expect.element(page.getByRole("table")).not.toBeInTheDocument();
});

it("requires a selection when more than ten models match, with no silent truncation", async () => {
    const items = "0123456789ab"
        .split("")
        .map((id) => ({ ...trainedModel(id), source }));
    const h = show(
        (url) => (url === byDataset ? filtered(items) : undefined),
        dataset,
    );
    await button("Several checkpoints").click();
    const compare = button("Compare selected");
    await expect.element(compare).toBeDisabled();
    const options = page.getByRole("checkbox");
    for (let i = 0; i < 9; i++) await options.nth(i).click();
    await expect.element(options.nth(9)).toBeDisabled();
    await expect.element(compare).toBeEnabled();
    await options.nth(0).click();
    await expect.element(options.nth(9)).toBeEnabled();
    expect(h.calls.map((x) => x.path)).toEqual([byDataset]);
});

it("drops the original base quote when switching to several checkpoints", async () => {
    const h = show((url) => {
        if (url === root + "?kind=causal-lm&limit=50")
            return response(200, {
                items: [checkpoint, c, b],
                errors: [],
                filters: { kind: "causal-lm" },
                next_cursor: null,
            });
        if (url === basePath) return response(200, baseReply(false));
        if (url === multiPath.replace("false", "true"))
            return response(200, three(true));
    });
    h.studio.managed.catalog = sagemakerCatalog({
        evaluation_only: { base: true, checkpoint: true },
    });
    await selectBase();
    await expect.element(checkButton).toBeVisible();
    await button("Several checkpoints").click();
    await expect.element(page.getByRole("table")).toHaveTextContent("owned-c");
    await expect
        .element(page.getByText("No base score yet"))
        .not.toBeInTheDocument();
    await expect.element(checkButton).not.toBeInTheDocument();
    await expect
        .element(page.getByText(/Choose two models/))
        .not.toBeInTheDocument();
    expect(h.calls.some((x) => x.path.includes("/recheck"))).toBe(false);
    expect(writesOf(h.calls)).toEqual([]);
});

it("rejects a comparison against another test file even if all result hashes agree", async () => {
    const other = {
        ...checkpoint,
        evaluation: {
            ...checkpoint.evaluation,
            dataset_sha256: "6".repeat(64),
        },
    };
    const h = show((url) => {
        if (url === byDataset)
            return filtered([c, b, other].map((m) => ({ ...m, source })));
        if (url === multiPath) return response(200, three());
    }, dataset);
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Couldn’t verify");
    await expect.element(page.getByRole("table")).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toEqual([]);
});
function limitedBase(
    replace: Record<string, unknown> = {},
    after: Record<string, unknown> = {},
) {
    const first = {
        reason: "project",
        available_usd: "0.946875",
        required_usd: "1.136250",
    };
    const block = {
        action: "blocked",
        reserved: false,
        launch_blocked: first,
        launch_blockers: [
            { ...first, over_limit_usd: "0.000000", shortfall_usd: "0.189375" },
        ],
        evaluation_floor_seconds: 60,
        inference_hold_usd: "0.000000",
        total_hold_usd: "1.136250",
        hourly_usd: "1.515",
        evaluation_budget: {
            minimum_seconds: 60,
            minimum_hold_usd: "0.782750",
            minimum_shortfall_usd: "0.000000",
            serving_seconds: 450,
            max_serving_usd: "0.946875",
        },
        ...replace,
    };
    const h = baseScreen(false, true, false, true, (secs) =>
        checkQuote(
            "base",
            false,
            true,
            secs === 900
                ? block
                : {
                      serving_seconds: secs,
                      quote_sha256: "8".repeat(64),
                      max_serving_usd: "0.946875",
                      hourly_usd: "1.515",
                      ...after,
                  },
        ),
    );
    h.studio.managed.catalog!.compute_rate = {
        hourly_usd: "1.515",
        run_overhead_usd: "0",
        cleanup_seconds: 1800,
    };
    return h;
}
const fitButton = page.getByRole("button", { name: "Review 7m 30s" });
it("requotes a shorter base check without starting it or changing the customer profile", async () => {
    const h = limitedBase();
    await selectBase();
    await checkButton.click();
    await expect.element(page.getByText("$0.189375 short")).toBeVisible();
    await expect.element(startButton).not.toBeInTheDocument();
    await fitButton.click();
    await expect
        .element(page.getByText("$0.946875 maximum hold", { exact: false }))
        .toBeVisible();
    await expect
        .element(page.getByText("Grading may time out.", { exact: false }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    const reads = h.calls.filter((x) => x.path.startsWith(checkPath + "?"));
    expect(reads.map((x) => x.path)).toEqual(
        [900, 450].map(
            (seconds) =>
                checkPath +
                "?target=base&serving_seconds=" +
                seconds +
                "&include_blocked=true",
        ),
    );
    for (const r of reads)
        expect(
            new Headers(r.options.headers).get("X-Faraday-Profile-SHA256"),
        ).toBe("d".repeat(64));
    await startButton.click();
    await expect.poll(() => h.studio.detail?.key).toMatch(/^managed-run:/);
    const posted = writesOf(h.calls);
    expect(posted).toHaveLength(1);
    expect(JSON.parse(String(posted[0].options.body))).toEqual({
        id: expect.any(String),
        target: "base",
        serving_seconds: 450,
        max_serving_usd: "0.946875",
        quote_sha256: "8".repeat(64),
    });
});
it("does not offer a shorter check that cannot fit the last measured window", async () => {
    const h = limitedBase({ evaluation_floor_seconds: 451 });
    await selectBase();
    await checkButton.click();
    await expect
        .element(page.getByText("Run blocked. Nothing reserved."))
        .toBeVisible();
    await expect.element(fitButton).not.toBeInTheDocument();
    await expect.element(startButton).not.toBeInTheDocument();
    await page.getByRole("button", { name: "Recheck limits" }).click();
    await expect.element(page.getByText("$0.189375 short")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});
it("rejects an approval token on a blocked quote", async () => {
    const h = limitedBase({ quote_sha256: "c".repeat(64) });
    await selectBase();
    await checkButton.click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("The estimate changed.");
    await expect.element(startButton).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});
it("cannot shorten an evaluation by changing the cases", async () => {
    const h = limitedBase({}, { max_samples: 1 });
    await selectBase();
    await checkButton.click();
    await fitButton.click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("The estimate changed.");
    await expect.element(startButton).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

const sharedTest = {
    models: { [a.id]: a.model_sha256, [b.id]: b.model_sha256 },
    test_sha256: "7".repeat(64),
    settings: { ...stricter, max_samples: 4 },
};
const matchBudgetPath =
    checkPath +
    "-plan?candidate=" +
    b.id +
    "&include_execution=true&matched=true";
const pairBudget = {
    profile_sha256: "d".repeat(64),
    reserved: false,
    serving_requests: 0,
    remaining_checks: 2,
    standard: {
        seconds: 900,
        hold_usd: "1.136250",
        remaining_hold_usd: "2.272500",
        shortfall_usd: "0.172500",
    },
    shorter: {
        seconds: 420,
        hold_usd: "1.034250",
        remaining_hold_usd: "2.068500",
        shortfall_usd: "0.000000",
    },
};

async function matchScreen(
    patch: Record<string, unknown> = {},
    role: "admin" | "viewer" = "admin",
    resume = false,
    refresh?: string,
    budget?: Record<string, unknown>,
) {
    const source = { ...a.source, kind: "datasets", id: "f".repeat(32) };
    let active: string | null = resume ? "e".repeat(32) : null;
    const left = active
        ? {
              ...checkpoint,
              source,
              phase: "failed",
              evaluation: null,
              serving_session: active,
              serving: {
                  ...checkpoint.serving,
                  evaluation_only: "checkpoint",
                  session_id: active,
              },
          }
        : { ...checkpoint, source };
    const data = report();
    data.baseline.settings = limits;
    data.candidate.settings = stricter;
    data.candidate.settings_sha256 = "8".repeat(64);
    data.difference = null;
    data.reasons = ["different_settings"];
    const h = show((url) => {
        if (url === root + "?kind=causal-lm&limit=50")
            return response(200, {
                items: [left, { ...b, source }],
                errors: [],
                filters: { kind: "causal-lm" },
                next_cursor: null,
            });
        if (url === root + "/" + a.id) return response(200, left);
        if (url === bPath) return response(200, data);
        if (url === matchBudgetPath && !budget)
            return response(409, { detail: "Review the checks separately." });
        if (
            url === matchBudgetPath ||
            url === prefix + b.id + "/matched?include_execution=true"
        ) {
            const finished =
                resume && h.calls.filter((x) => x.path === url).length > 1;
            return response(200, {
                ...(url === matchBudgetPath ? budget : {}),
                matched_test: sharedTest,
                baseline: {
                    run_id: a.id,
                    state:
                        finished || (refresh && !active)
                            ? "retry"
                            : active
                              ? "active"
                              : "ready",
                    evaluation_run_id: active ?? (refresh ? a.id : null),
                    refresh_reason: active ? undefined : refresh,
                },
                candidate: {
                    run_id: b.id,
                    state: "ready",
                    evaluation_run_id: null,
                },
                comparison: null,
            });
        }
        if (
            url ===
            checkPath +
                "?target=checkpoint&serving_seconds=420&include_blocked=true&match_with=" +
                b.id
        )
            return checkQuote("checkpoint", false, false, {
                ...(budget
                    ? { profile_sha256: "d".repeat(64), previous_attempt: null }
                    : {}),
                ...patch,
                matched_test: sharedTest,
                metric: "exact_match",
                remaining_checks: 2,
                serving_seconds: 420,
                max_serving_usd: "1.034250",
                remaining_hold_usd: "2.068500",
                quote_sha256: "8".repeat(64),
                pair_fits_budget: true,
            });
        if (
            url ===
            checkPath +
                "?target=checkpoint&serving_seconds=900&include_blocked=true&match_with=" +
                b.id
        )
            return checkQuote("checkpoint", false, false, {
                ...(budget
                    ? { profile_sha256: "d".repeat(64), previous_attempt: null }
                    : {}),
                matched_test: sharedTest,
                metric: "exact_match",
                remaining_checks: 2,
                remaining_hold_usd: "2.272500",
                pair_fits_budget: true,
                ...patch,
            });
        if (url === checkPath) {
            active = JSON.parse(
                String(writesOf(h.calls)[0].options.body),
            ).id.replaceAll("-", "");
            return response(202, {
                id: active,
                revision: 1,
                progress: {},
                compute: [],
                serving_from: a.id,
                phase: "queued",
                evaluation_only: "checkpoint",
                request: { serving_requests: 0 },
            });
        }
        return undefined;
    });
    h.studio.workspace!.workspace_role = role;
    h.studio.managed.catalog = sagemakerCatalog({
        evaluation_only: { base: false, checkpoint: true },
        compute: { profile_sha256: "d".repeat(64) },
    });
    await choose.selectOptions(b.id);
    await button("Match test settings").click();
    await expect
        .element(page.getByText("4 test cases · exact match · 100% required"))
        .toBeVisible();
    return h;
}

it("reopens an active pair after reload and lets the operator review an ungraded retry after cleanup", async () => {
    const h = await matchScreen({}, "admin", true);
    await expect
        .element(page.getByText("In progress", { exact: true }))
        .toBeVisible();
    expect(h.calls.some((x) => x.path.includes("/recheck"))).toBe(false);
    await button("Refresh results").click();
    await button("Review baseline cost").click();
    await expect.element(startButton).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([
    ["execution_changed", "Inference settings changed"],
    ["grader_changed", "Grader changed"],
])(
    "explains why a saved score needs a new check (%s)",
    async (reason, label) => {
        await page.viewport(320, 800);
        const h = await matchScreen({}, "admin", false, reason);
        await expect
            .element(page.getByText("2 evaluations left"))
            .toBeVisible();
        await expect
            .element(page.getByText(label + " · Recheck required"))
            .toBeVisible();
        await expect
            .element(page.getByText("No grade"))
            .not.toBeInTheDocument();
        await expect.element(button("View previous run")).toBeVisible();
        expect(h.calls.some((c) => c.path.includes("/recheck?"))).toBe(false);
        await button("Review baseline cost").click();
        await expect
            .element(page.getByText(/Both checks · \$2.272500/))
            .toBeVisible();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it("shows both holds up front but submits only the approved checkpoint with its peer", async () => {
    const h = await matchScreen({ pair_fits_budget: false });
    await button("Review baseline cost").click();
    await expect
        .element(page.getByText("Both checks · $2.272500", { exact: false }))
        .toBeVisible();
    await expect
        .element(
            page.getByText("current budget covers only one", { exact: false }),
        )
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    await startButton.click();
    await expect
        .element(page.getByText("In progress", { exact: true }))
        .toBeVisible();
    await expect
        .element(button("Review candidate cost"))
        .not.toBeInTheDocument();
    const writes = writesOf(h.calls);
    expect(writes).toHaveLength(1);
    expect(JSON.parse(String(writes[0].options.body))).toEqual({
        id: expect.any(String),
        target: "checkpoint",
        match_with: b.id,
        serving_seconds: 900,
        max_serving_usd: "1.136250",
        quote_sha256: "4".repeat(64),
    });
});

it("requotes a shorter window before authorizing the new hold", async () => {
    const h = await matchScreen({
        source_profile_sha256: "1".repeat(64),
        profile_sha256: "d".repeat(64),
        evaluation_floor_seconds: 296,
        original_startup_ms: 288702,
    });
    await button("Review baseline cost").click();
    await button("Review 7 min limit").click();
    await expect
        .element(page.getByText("Both checks · $2.068500", { exact: false }))
        .toBeVisible();
    await expect
        .element(page.getByText("Grading may time out.", { exact: false }))
        .toBeVisible();
    await button("Review default limit").click();
    await button("Review 7 min limit").click();
    expect(writesOf(h.calls)).toHaveLength(0);
    await startButton.click();
    const [submitted] = writesOf(h.calls);
    expect(JSON.parse(String(submitted.options.body))).toMatchObject({
        serving_seconds: 420,
        match_with: b.id,
        max_serving_usd: "1.034250",
        quote_sha256: "8".repeat(64),
    });
});

it("explains a new pool hold before approving a saved evaluation", async () => {
    const h = await matchScreen({
        source_profile_sha256: "1".repeat(64),
        profile_sha256: "d".repeat(64),
    });
    await button("Review baseline cost").click();
    await expect
        .element(
            page.getByText("Uses the current AWS profile.", { exact: false }),
        )
        .toBeVisible();
    await expect.element(startButton).toBeEnabled();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([
    { source_profile_sha256: "1".repeat(64) },
    { source_profile_sha256: "d".repeat(64), profile_sha256: "d".repeat(64) },
    { source_profile_sha256: "1".repeat(64), profile_sha256: "2".repeat(64) },
    { remaining_hold_usd: "1.136250" },
    {
        matched_test: {
            ...sharedTest,
            models: { ...sharedTest.models, [b.id]: c.model_sha256 },
        },
    },
    {
        matched_test: {
            ...sharedTest,
            settings: { ...sharedTest.settings, max_tokens: 256 },
        },
    },
])("refuses a mismatched pair quote %#", async (patch) => {
    const h = await matchScreen(patch);
    await button("Review baseline cost").click();
    await expect
        .element(page.getByText("The estimate changed. Reopen this model."))
        .toBeVisible();
    await expect.element(startButton).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("shows viewers the test without quoting either checkpoint", async () => {
    const h = await matchScreen({}, "viewer");
    await expect
        .element(
            page.getByText(
                "Ask a workspace operator or admin to run this evaluation.",
            ),
        )
        .toBeVisible();
    await expect
        .element(button("Review baseline cost"))
        .not.toBeInTheDocument();
    expect(h.calls.some((x) => x.path.includes("/recheck"))).toBe(false);
    expect(writesOf(h.calls)).toHaveLength(0);
});

function reusableScreen(change = "") {
    const source = { ...a.source, kind: "datasets", id: "f".repeat(64) };
    const held_out_cases = change === "sampled" ? 14 : 4;
    const left = { ...checkpoint, source, held_out_cases };
    const right = {
        ...b,
        held_out_cases:
            change === "unknown count"
                ? undefined
                : change === "wrong count"
                  ? 5
                  : held_out_cases,
        evaluation: { ...checkpoint.evaluation },
        base_sha256: a.model_sha256,
        source: { ...source },
    };
    const data = report(false);
    data.candidate.gate_passed = true;
    data.baseline.settings = { ...limits, max_samples: 4 };
    data.candidate.settings = { ...data.baseline.settings };
    data.candidate.settings_sha256 = "8".repeat(64);
    data.reasons.unshift("different_settings");
    if (change === "timeout")
        data.candidate.settings.request_timeout_seconds = 15;
    if (change === "no settings") data.baseline.settings = null;
    if (change === "raw orders")
        data.baseline.raw_order_minimum =
            data.candidate.raw_order_minimum = 0.95;
    if (change === "higher cap")
        data.baseline.settings!.max_samples =
            data.candidate.settings.max_samples = 100;
    if (change === "customer") right.source.evidence_kind = "customer";
    if (change === "other dataset") right.source.id = "a".repeat(64);
    if (change === "test file") {
        right.evaluation.dataset_sha256 = data.candidate.test_sha256 =
            "9".repeat(64);
        data.reasons.unshift("different_tests");
    }
    if (change === "rechecked") data.baseline.has_recheck = true;
    const h = show((url) => {
        if (url === root + "?kind=causal-lm&limit=50")
            return response(200, {
                items: [left, right],
                errors: [],
                filters: { kind: "causal-lm" },
                next_cursor: null,
            });
        if (url === bPath) return response(200, data);
        if (
            change === "rechecked" &&
            url === bPath.replace("latest=false", "latest=true")
        )
            return response(200, {
                ...data,
                latest: true,
                baseline: {
                    ...data.baseline,
                    evaluation_run_id: "1".repeat(32),
                },
            });
        if (
            url ===
            checkPath +
                "?target=checkpoint&serving_seconds=900&include_blocked=true"
        )
            return checkQuote("checkpoint", false, false, {
                profile_sha256: "d".repeat(64),
                source_profile_sha256: "1".repeat(64),
                metric: "exact_match",
            });
        if (url === checkPath) {
            const body = JSON.parse(String(writesOf(h.calls)[0].options.body));
            return response(202, {
                id: body.id.replaceAll("-", ""),
                revision: 1,
                progress: {},
                compute: [],
                serving_from: a.id,
                phase: "queued",
                evaluation_only: "checkpoint",
                request: { serving_requests: 0 },
            });
        }
        return undefined;
    });
    h.studio.workspace!.workspace_role =
        change === "viewer" ? "viewer" : "admin";
    h.studio.managed.catalog = sagemakerCatalog({
        evaluation_only: { base: false, checkpoint: change !== "no worker" },
        compute: { profile_sha256: "d".repeat(64) },
    });
    return h;
}

it("offers a reusable check across worker versions without ranking incompatible results", async () => {
    const h = reusableScreen();
    await choose.selectOptions(b.id);
    await expect
        .element(page.getByText("Results can’t be ranked"))
        .toBeVisible();
    await expect.element(button("View test for this pair")).toBeVisible();
    await expect.element(button("Review evaluation · Candidate")).toBeVisible();
    await expect.element(checkBaseline).toBeVisible();
    expect(h.calls.some((c) => c.path.includes("/recheck"))).toBe(false);
    await checkBaseline.click();
    await expect
        .element(page.getByText(/You can reuse the score/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    await startButton.click();
    await expect.poll(() => h.studio.detail?.key).toMatch(/^managed-run:/);
    const writes = writesOf(h.calls);
    expect(writes).toHaveLength(1);
    expect(writes[0].path).toBe(checkPath);
    const body = JSON.parse(String(writes[0].options.body));
    expect(body.target).toBe("checkpoint");
    expect(body).not.toHaveProperty("match_with");
    expect(
        h.calls.some(
            (c) => c.path.includes("/serve") || c.path.includes("/matched"),
        ),
    ).toBe(false);
});

it.each([
    "timeout",
    "no settings",
    "raw orders",
    "sampled",
    "unknown count",
    "wrong count",
    "customer",
    "other dataset",
    "test file",
    "rechecked",
    "no worker",
    "viewer",
])("keeps the reusable shortcut off for %s", async (change) => {
    const h = reusableScreen(change);
    await choose.selectOptions(b.id);
    await expect
        .element(page.getByText("Results can’t be ranked"))
        .toBeVisible();
    await expect.element(checkBaseline).not.toBeInTheDocument();
    await expect
        .element(button("View test for this pair"))
        .not.toBeInTheDocument();
    expect(h.calls.some((c) => c.path.includes("/recheck"))).toBe(false);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("explains a profile conflict on either checkpoint and returns to the comparison", async () => {
    const h = await matchScreen();
    const route = h.route!;
    h.route = async (url, options) =>
        url.startsWith(checkPath + "?")
            ? response(409, {
                  detail: "Restore the run's exact compute profile before dispatch or cleanup",
              })
            : route(url, options);
    await button("Review baseline cost").click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(/original compute profile/);
    await expect.element(startButton).not.toBeInTheDocument();
    await button("Back to comparison").click();
    await expect.element(button("Review candidate cost")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("offers one check per model when the cap exceeds the entire test file", async () => {
    const h = reusableScreen("higher cap");
    await choose.selectOptions(b.id);
    await expect.element(checkBaseline).toBeVisible();
    await expect.element(button("Review evaluation · Candidate")).toBeVisible();
    expect(h.calls.some((c) => c.path.includes("/recheck"))).toBe(false);
});

it("lets the operator review the latest scores before quoting another private check", async () => {
    const h = reusableScreen("rechecked");
    await choose.selectOptions(b.id);
    await button("Use latest rechecks").click();
    await expect.element(checkBaseline).toBeVisible();
    await button("Show originals").click();
    await expect.element(button("Use latest rechecks")).toBeVisible();
    await expect.element(checkBaseline).not.toBeInTheDocument();
    expect(h.calls.some((c) => c.path.includes("/recheck"))).toBe(false);
    expect(writesOf(h.calls)).toHaveLength(0);
});

const estimatePath =
    checkPath +
    "-plan?candidate=" +
    c.id +
    "&candidate=" +
    b.id +
    "&include_execution=true";
function planScreen(change = "") {
    const profile = "d".repeat(64);
    const data = three();
    const settings = { ...limits, max_samples: 4 };
    const sides = [data.baseline, ...data.rows.map((r) => r.candidate)];
    const [left, other, right] = sides;
    for (const s of sides) {
        s.settings = settings;
        s.has_recheck = false;
        s.receipt_verified = s === other;
        if (s !== other) s.grader_sha256 = null;
    }
    if (change === "newer") left.has_recheck = true;
    if (change === "worker") {
        left.receipt_verified = true;
        left.grader_sha256 = other.grader_sha256;
        left.settings_sha256 = "7".repeat(64);
    }
    if (change === "limits") right.settings = { ...settings, max_tokens: 8 };
    for (const row of data.rows) {
        row.difference = null;
        row.reasons =
            change === "worker" ? ["different_settings"] : ["missing_grader"];
    }
    if (change === "limits") {
        right.settings_sha256 = "8".repeat(64);
        data.rows[1].reasons.unshift("different_settings");
    }
    const models = [c, b, a].map((m) => ({
        ...m,
        source: { ...m.source, ...source },
        held_out_cases: 4,
        base_sha256: m === a ? b.model_sha256 : a.model_sha256,
        evaluation: checkpoint.evaluation,
    }));
    const plan = {
        profile_sha256: profile,
        dataset_id: dataset,
        test_sha256: left.test_sha256,
        grader_sha256: other.grader_sha256,
        settings_sha256:
            change === "wrong worker" ? "9".repeat(64) : other.settings_sha256,
        reserved: false,
        serving_requests: 0,
        held_out_cases: 4,
        settings,
        standard: { hold_usd: "2.272500", shortfall_usd: "0.272500" },
        shorter: {
            hold_usd: change === "incorrect total" ? "0.100000" : "1.868500",
            shortfall_usd: "0.000000",
        },
        checks: sides.map((s) => ({
            run_id: s.run_id,
            evaluation_run_id: s.evaluation_run_id,
            model_sha256: s.model_sha256,
            state: s === other ? "graded" : "needs_check",
            standard:
                s === other ? null : { seconds: 900, hold_usd: "1.136250" },
            shorter:
                s === other ? null : { seconds: 420, hold_usd: "0.934250" },
        })),
    };
    if (change === "different grade")
        plan.checks[0].evaluation_run_id = "f".repeat(32);
    const h = show((url) => {
        if (url === byDataset) return filtered(models);
        if (url === multiPath) return response(200, data);
        if (url === estimatePath) return response(200, plan);
        if (
            url ===
            checkPath +
                "?target=checkpoint&serving_seconds=420&include_blocked=true"
        )
            return checkQuote("checkpoint", false, false, {
                serving_seconds: 420,
                profile_sha256: profile,
                source_profile_sha256: "1".repeat(64),
                metric: "exact_match",
                max_serving_usd:
                    change === "new price" ? "0.934251" : "0.934250",
                ...(change === "new grade"
                    ? { previous_grade: "f".repeat(32) }
                    : {}),
            });
        if (url === checkPath) {
            const body = JSON.parse(String(writesOf(h.calls)[0].options.body));
            return response(202, {
                id: body.id.replaceAll("-", ""),
                revision: 1,
                progress: {},
                compute: [],
                serving_from: a.id,
                phase: "queued",
                evaluation_only: "checkpoint",
                request: { serving_requests: 0 },
            });
        }
    }, dataset);
    h.studio.workspace!.workspace_role =
        change === "viewer" ? "viewer" : "admin";
    h.studio.managed.catalog = sagemakerCatalog({
        evaluation_only: { base: false, checkpoint: true },
        compute: { profile_sha256: profile },
    });
    return h;
}
const estimateChecks = () => button("Estimate remaining checks");
const reviewFirst = () => button("Review check for owned-a · tiny");
const shortLimits = () => page.getByRole("radio", { name: /Shorter limits/ });

it("prices missing grades once, then requests just the selected shorter limit", async () => {
    await page.viewport(320, 780);
    const h = planScreen();
    await expect.element(estimateChecks()).toBeVisible();
    expect(h.calls.map((c) => c.path)).toEqual([byDataset, multiPath]);
    await estimateChecks().click();
    await expect.element(page.getByText("Already graded")).toBeVisible();
    await expect
        .element(page.getByRole("region", { name: "Evaluation plan" }))
        .toHaveTextContent("2 checks left");
    await expect.element(page.getByText(/\$0\.2725 over budget/)).toBeVisible();
    await shortLimits().click();
    await expect
        .element(page.getByText(/Fits the current budget/))
        .toBeVisible();
    expect(h.calls.map((c) => c.path)).toEqual([
        byDataset,
        multiPath,
        estimatePath,
    ]);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        innerWidth,
    );
    await reviewFirst().click();
    await expect.element(startButton).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    await startButton.click();
    await expect.poll(() => h.studio.detail?.key).toMatch(/^managed-run:/);
    const writes = writesOf(h.calls);
    expect(writes).toHaveLength(1);
    expect(writes[0].path).toBe(checkPath);
    const body = JSON.parse(String(writes[0].options.body));
    expect(body).toMatchObject({
        target: "checkpoint",
        serving_seconds: 420,
        max_serving_usd: "0.934250",
    });
    expect(body).not.toHaveProperty("match_with");
});

it.each(["viewer", "newer", "limits"])(
    "does not plan from an ineligible table (%s)",
    async (change) => {
        const h = planScreen(change);
        await expect
            .element(page.getByText("Excluded from comparison"))
            .toBeVisible();
        await expect.element(estimateChecks()).not.toBeInTheDocument();
        expect(h.calls).toHaveLength(2);
    },
);

it("includes the cost of replacing an incompatible worker score exactly once", async () => {
    const h = planScreen("worker");
    await estimateChecks().click();
    const plan = page.getByRole("region", { name: "Evaluation plan" });
    await expect
        .element(plan.getByText("Inference settings changed"))
        .toBeVisible();
    await expect
        .element(plan.getByText("2 checks left · 4 cases each"))
        .toBeVisible();
    await expect.element(plan.getByText("Already graded")).toBeVisible();
    await expect.element(reviewFirst()).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each(["incorrect total", "different grade", "wrong worker"])(
    "rejects mismatched estimates (%s)",
    async (change) => {
        const h = planScreen(change);
        await estimateChecks().click();
        await expect
            .element(page.getByText(/The results or prices changed/))
            .toBeVisible();
        await expect.element(reviewFirst()).not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);
it.each(["new price", "new grade"])(
    "blocks a stale individual limit (%s)",
    async (change) => {
        const h = planScreen(change);
        await estimateChecks().click();
        await shortLimits().click();
        await reviewFirst().click();
        await expect
            .element(page.getByText(/The evaluation plan changed/))
            .toBeVisible();
        await expect.element(startButton).not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

function trainingComparison(legacy?: number) {
    const examples = [checkpoint, b].map((m, index) =>
        index === legacy
            ? m
            : {
                  ...m,
                  base_sha256: "1".repeat(64),
                  name: index ? "stock-sft" : "stock-lora",
                  metadata: {
                      project: "orders",
                      owner: "operator",
                      lora_rank: 16,
                      evidence_kind: "synthetic",
                      starting_point: "base",
                  },
                  training: {
                      steps: 64,
                      max_length: index ? 512 : 2048,
                      ...(index ? { sample_every_steps: 8 } : {}),
                  },
              },
    );
    return show((url) => {
        if (url === root + "?kind=causal-lm&limit=50")
            return response(200, {
                items: examples,
                errors: [],
                filters: { kind: "causal-lm" },
                next_cursor: null,
            });
        if (url === bPath) return response(200, report(false));
    });
}

it.each([0, 1])(
    "keeps the known settings when checkpoint %i has no metadata",
    async (legacy) => {
        const h = trainingComparison(legacy);
        await choose.selectOptions(b.id);
        const card = page.getByRole("region", { name: "Training settings" });
        await expect
            .element(card)
            .toHaveTextContent(
                legacy
                    ? "Baseline · SFT · LoRA rank 16 · 64 steps · 2,048 tokens max per example"
                    : "Candidate · SFT · LoRA rank 16 · 64 steps · 512 tokens max per example · sample every 8 steps",
            );
        await expect
            .element(card)
            .toHaveTextContent(
                (legacy ? "Candidate" : "Baseline") + " · Settings unavailable",
            );
        await expect.element(card).not.toHaveTextContent("Both checkpoints");
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it("shows the actual training method and limits before a matched evaluation", async () => {
    await page.viewport(320, 780);
    const h = trainingComparison();
    h.studio.managed.catalog = sagemakerCatalog({
        evaluation_only: { checkpoint: true, base: false },
    });
    await choose.selectOptions(b.id);
    const card = page.getByRole("region", { name: "Training settings" });
    await expect
        .element(card)
        .toHaveTextContent(
            "Baseline · SFT · LoRA rank 16 · 64 steps · 2,048 tokens max per example",
        );
    await expect
        .element(card)
        .toHaveTextContent(
            "Candidate · SFT · LoRA rank 16 · 64 steps · 512 tokens max per example · sample every 8 steps",
        );
    await expect
        .element(card)
        .toHaveTextContent("This pool can’t start a new base evaluation.");
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        innerWidth,
    );
    expect(h.calls.map((x) => x.path)).toEqual([
        root + "?kind=causal-lm&limit=50",
        bPath,
    ]);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps training notes out of old records with no training metadata", async () => {
    show((url) => (url === bPath ? response(200, report()) : undefined));
    await choose.selectOptions(b.id);
    await expect.element(page.getByText("-25 pp")).toBeVisible();
    await expect
        .element(page.getByRole("region", { name: "Training settings" }))
        .not.toBeInTheDocument();
});

it("opens the exact selection and can switch to latest without comparing unselected rows", async () => {
    const url = root + "?kind=causal-lm&limit=50";
    const latest = multiPath.replace("false", "true");
    const h = show(
        (path) => {
            if (path === url)
                return response(200, {
                    items: [trainedModel("d"), c, a, b],
                    errors: [],
                    filters: { kind: "causal-lm" },
                    next_cursor: null,
                });
            if (path === multiPath) return response(200, three());
            if (path === latest) return response(200, three(true));
        },
        undefined,
        [a.id, c.id, b.id],
    );
    await expect.element(page.getByText(/2 of 2 matched/)).toBeVisible();
    await expect
        .element(page.getByRole("combobox", { name: "Baseline" }))
        .toHaveValue(a.id);
    await expect
        .element(page.getByRole("option", { name: /owned-d/ }))
        .not.toBeInTheDocument();
    await button("Use latest rechecks").click();
    await expect.element(page.getByText(/2 of 2 matched/)).toBeVisible();
    expect(h.calls.map((x) => x.path)).toEqual([url, multiPath, latest]);
    expect(writesOf(h.calls)).toEqual([]);
});

it("rejects a repeated checkpoint before fetching the comparison", async () => {
    const h = show(() => undefined, undefined, [a.id, b.id, a.id]);
    await expect
        .element(page.getByText(/Couldn.t load saved models/))
        .toBeVisible();
    expect(h.calls).toHaveLength(0);
});

function recoveredPairScreen(
    rotated: boolean,
    priorId?: string,
    quoteInput = 512,
) {
    const result = report();
    result.latest = true;
    result.difference = null;
    result.reasons = ["different_settings"];
    result.baseline.settings = limits;
    result.candidate.settings = sharedTest.settings;
    result.candidate.settings_sha256 = "8".repeat(64);
    const items = [checkpoint, b].map((m, i) => {
        const side = i ? result.candidate : result.baseline;
        side.evaluation_run_id = (i ? "2" : "1").repeat(32);
        side.has_recheck = true;
        return {
            ...m,
            phase: "failed",
            evaluation: null,
            evaluation_run_id: side.evaluation_run_id,
            training: { max_length: i ? 512 : 2048 },
            source: { ...m.source, kind: "datasets", id: "f".repeat(64) },
        };
    });
    const h = show(
        (url) => {
            if (url.startsWith(root + "?"))
                return response(200, {
                    items,
                    errors: [],
                    filters: { kind: "causal-lm" },
                    next_cursor: null,
                });
            if (url === bPath.replace("latest=false", "latest=true"))
                return response(200, result);
            if (
                url ===
                checkPath +
                    "?target=checkpoint&serving_seconds=900&include_blocked=true&match_with=" +
                    b.id
            )
                return checkQuote("checkpoint", false, false, {
                    previous_attempt: null,
                    profile_sha256: "d".repeat(64),
                    ...(rotated
                        ? {
                              source_profile_sha256: "1".repeat(64),
                          }
                        : {}),
                    matched_test: sharedTest,
                    metric: "exact_match",
                    remaining_checks: 1,
                    max_input_tokens: quoteInput,
                    remaining_hold_usd: "1.136250",
                    pair_fits_budget: true,
                });
            if (url === matchBudgetPath)
                return response(200, {
                    ...pairBudget,
                    remaining_checks: 1,
                    standard: {
                        ...pairBudget.standard,
                        remaining_hold_usd: "1.136250",
                        shortfall_usd: "0.000000",
                    },
                    shorter: null,
                    matched_test: sharedTest,
                    max_input_tokens: 512,
                    baseline: {
                        run_id: a.id,
                        state: "ready",
                        evaluation_run_id: null,
                    },
                    candidate: {
                        run_id: b.id,
                        state: "graded",
                        evaluation_run_id:
                            priorId ?? items[1].evaluation_run_id,
                    },
                    comparison: null,
                });
        },
        undefined,
        [a.id, b.id],
    );
    h.studio.workspace!.workspace_role = "admin";
    h.studio.managed.catalog = sagemakerCatalog({
        evaluation_only: { base: false, checkpoint: true },
        compute: { profile_sha256: "d".repeat(64) },
    });
    return h;
}

it.each([false, true])(
    "opens recovered scores and prices only the missing matched check (new AWS pool %s)",
    async (rotated) => {
        const h = recoveredPairScreen(rotated);
        await expect.element(button("Show originals")).toBeVisible();
        await button("Match test settings").click();
        await expect.element(button("Review baseline cost")).toBeVisible();
        await expect.element(page.getByText(/512 input tokens/)).toBeVisible();
        await expect
            .element(page.getByText("$1.13625 maximum hold"))
            .toBeVisible();
        await expect
            .element(page.getByText("1 score reused · 1 evaluation left"))
            .toBeVisible();
        await expect
            .element(page.getByText("Score saved · 3 of 4 passed"))
            .toBeVisible();
        expect(h.calls.some((x) => x.path.includes("/recheck?"))).toBe(false);
        await expect
            .element(button("Review candidate cost"))
            .not.toBeInTheDocument();
        await button("Review baseline cost").click();
        await expect.element(startButton).toBeVisible();
        await expect
            .element(page.getByText(/Both checks ·/))
            .not.toBeInTheDocument();
        if (rotated)
            await expect
                .element(page.getByText(/Uses the current AWS profile/))
                .toBeVisible();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it("refuses a new quote that widens the shared input limit", async () => {
    const h = recoveredPairScreen(false, undefined, 2048);
    await button("Match test settings").click();
    await button("Review baseline cost").click();
    await expect.element(page.getByRole("alert")).toBeVisible();
    await expect.element(startButton).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("does not display a saved score from another evaluation", async () => {
    const h = recoveredPairScreen(false, "9".repeat(32));
    await button("Match test settings").click();
    await expect.element(button("Review baseline cost")).toBeVisible();
    await expect
        .element(page.getByText("Score saved", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText(/Score saved ·/))
        .not.toBeInTheDocument();
    expect(h.calls.some((x) => x.path.includes("/recheck?"))).toBe(false);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("recomputes the default for a new pair but keeps an explicit score choice", async () => {
    const child = "1".repeat(32);
    const recovered = {
        ...a,
        phase: "failed",
        evaluation: null,
        evaluation_run_id: child,
    };
    const modes: boolean[] = [];
    show(
        (url) => {
            if (url.startsWith(root + "?"))
                return response(200, {
                    items: [recovered, b, c],
                    errors: [],
                    filters: { kind: "causal-lm" },
                    next_cursor: null,
                });
            if (!url.includes("/compare/")) return;
            const [left, right] = url.split("?")[0].split("/compare/");
            const baseline = left.endsWith(a.id) ? recovered : c;
            const candidate = right === b.id ? b : c;
            const r = report();
            r.latest = url.includes("latest=true");
            modes.push(r.latest);
            r.baseline.run_id = baseline.id;
            r.baseline.model_sha256 = baseline.model_sha256!;
            r.baseline.has_recheck = baseline === recovered;
            r.baseline.evaluation_run_id =
                r.latest && r.baseline.has_recheck ? child : baseline.id;
            r.candidate.run_id = r.candidate.evaluation_run_id = candidate.id;
            r.candidate.model_sha256 = candidate.model_sha256!;
            if (r.baseline.has_recheck && !r.latest) {
                r.baseline.scores = null;
                r.baseline.gate_passed = null;
                r.baseline.receipt_verified = false;
                r.difference = null;
                r.reasons = ["missing_scores"];
            }
            return response(200, r);
        },
        undefined,
        [a.id, b.id],
    );
    const left = page.getByRole("combobox", { name: "Baseline" });
    await expect.element(button("Show originals")).toBeVisible();
    await left.selectOptions(c.id);
    await expect
        .element(page.getByText("Original evaluations", { exact: true }))
        .toBeVisible();
    await left.selectOptions(a.id);
    await button("Show originals").click();
    await expect.element(button("Use latest rechecks")).toBeVisible();
    await choose.selectOptions(c.id);
    await expect.poll(() => modes).toEqual([true, false, true, false, false]);
    await button("Use latest rechecks").click();
    await expect.element(button("Show originals")).toBeVisible();
    await choose.selectOptions(b.id);
    await expect
        .poll(() => modes)
        .toEqual([true, false, true, false, false, true, true]);
});

it("prices the shared deadline before quoting either model and launches only the selected check", async () => {
    await page.viewport(320, 830);
    const h = await matchScreen({}, "admin", false, undefined, pairBudget);
    const budget = page.getByRole("group", { name: "Evaluation budget" });
    await expect.element(budget).toHaveTextContent("$2.2725 maximum hold");
    await expect.element(budget).toHaveTextContent("$0.1725 over budget");
    expect(
        h.calls.filter((c) => c.path.includes("/recheck")).map((c) => c.path),
    ).toEqual([matchBudgetPath]);
    await budget.getByRole("checkbox").click();
    await expect.element(budget).toHaveTextContent("$2.0685 maximum hold");
    await expect.element(budget).toHaveTextContent("Fits the current budget");
    await expect.element(budget).toHaveTextContent("time out");
    await button("Review baseline cost").click();
    await expect.element(startButton).toBeEnabled();
    expect(writesOf(h.calls)).toHaveLength(0);
    await startButton.click();
    const writes = writesOf(h.calls);
    expect(writes).toHaveLength(1);
    expect(writes[0].path).toBe(checkPath);
    expect(JSON.parse(String(writes[0].options.body))).toMatchObject({
        match_with: b.id,
        serving_seconds: 420,
        max_serving_usd: "1.034250",
    });
});

it.each([
    { previous_attempt: "e".repeat(32) },
    { max_serving_usd: "1.236250", remaining_hold_usd: "2.472500" },
    { profile_sha256: "2".repeat(64) },
])("rejects stale matched plan terms %# before approval", async (patch) => {
    const h = await matchScreen(patch, "admin", false, undefined, pairBudget);
    await button("Review baseline cost").click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(
            "profile_sha256" in patch
                ? "The estimate changed."
                : "The evaluation plan changed.",
        );
    await expect.element(startButton).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});
