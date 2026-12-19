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
import { openModelComparison, type Comparison } from "./comparison.ts";
import { trainedModel } from "./testing/fixtures.ts";

const a = trainedModel("a");
const b = { ...trainedModel("b"), model_sha256: "d".repeat(64) };
const c = { ...trainedModel("c"), model_sha256: "e".repeat(64) };
const choose = page.getByRole("combobox", { name: "Candidate" });
const root = "/v1/trained-models";
const prefix = `${root}/${a.id}/compare/`;
const bPath = `${prefix}${b.id}?latest=false`;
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
    openModelComparison(h.studio, a.id);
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
            : url === `${root}/${b.id}/compare/${a.id}?latest=false`
              ? response(200, reverse)
              : undefined,
    );
    await choose.selectOptions(b.id);
    await expect.element(page.getByText("-25 pp")).toBeVisible();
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
