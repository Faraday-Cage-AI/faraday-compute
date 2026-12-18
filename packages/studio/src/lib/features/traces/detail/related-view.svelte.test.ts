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
import { openTraceRelated } from "../open.ts";
import RelatedView from "./related-view.svelte";
import { step } from "./testing/fixtures.ts";
import type { TraceRelated } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const path = "/v1/traces/b/related";

const related = (): TraceRelated => ({
    anchor_id: "b",
    project: "synthetic",
    evidence_kind: "synthetic",
    context: { trace_id: "123" },
    total: 101,
    limit: 100,
    truncated: true,
    items: [
        step("b", "a", { operation: "reserve-stock" }),
        step("orphan", "missing"),
        step("a", null, {
            model: "tiny-model",
            code_revision: "abcdef1234567",
        }),
        step("x", "y"),
        step("y", "x"),
    ],
    missing_parents: ["missing"],
    cycle_spans: ["x", "y"],
    errors: [{ id: "bad" }],
});

function show(
    route: (h: ReturnType<typeof createHarness>) => Promise<Response>,
) {
    const h = connectHarness(createHarness());
    h.route = async (url) => (url === path ? route(h) : h.normal(url));
    openTraceRelated(h.studio, "b");
    render(RelatedView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });
    return h;
}

it("shows children after their parents, the honest warnings and the selected step", async () => {
    const h = show(async (h) => h.response(200, related()));

    const list = page.getByRole("list", { name: "Related request steps" });
    await expect.element(list).toBeVisible();
    await expect
        .element(page.getByRole("heading", { name: "5 recorded steps" }))
        .toBeVisible();
    const items = list.getByRole("listitem").elements();
    expect(items.map((item) => item.getAttribute("data-depth"))).toEqual([
        "0",
        "1",
        "0",
        "0",
        "1",
    ]);
    expect(items[1].textContent).toContain("reserve-stock");
    expect(items[1].textContent).toContain("Selected");
    expect(items[0].textContent).toContain("Root step");
    expect(items[0].textContent).toContain("tiny-model");
    expect(items[0].textContent).not.toContain("abcdef1234");
    const revision = page.getByText(/^abcdef1234/);
    await expect.element(revision).not.toBeVisible();
    await page.getByText("Request and step IDs").click();
    await expect.element(revision).toBeVisible();
    for (const text of [
        /partial view/,
        /parent step is outside/,
        /form a cycle/,
        /failed integrity/,
    ])
        await expect.element(page.getByText(text)).toBeVisible();
    expect(
        page.getByText("Cycle in parent links", { exact: true }).elements(),
    ).toHaveLength(2);
    await expect
        .element(page.getByText("<script>canary</script>").first())
        .toBeVisible();
    expect(document.querySelector("ol img, ol script")).toBeNull();

    await page.getByRole("button", { name: "Back to capture" }).click();
    expect(h.studio.detail?.key).toBe("trace:b");
});

it("opens a step as its own capture", async () => {
    const h = show(async (h) => h.response(200, related()));

    await page.getByRole("button", { name: "reserve-stock" }).click();

    expect(h.studio.detail).toMatchObject({
        key: "trace:b",
        title: "reserve-stock",
    });
});

it("a capture without parent information offers to connect services", async () => {
    const h = show(async (h) =>
        h.response(200, { anchor_id: "b", context: null }),
    );

    await expect
        .element(page.getByText(/This capture has no parent information/))
        .toBeVisible();
    await page.getByRole("button", { name: "Connect services" }).click();
    expect(h.studio.detail?.key).toBe("trace-linked-guide");
});

it("shows a failed read with a retry", async () => {
    let fail = true;
    show(async (h) =>
        fail
            ? h.response(404, { detail: "Not found" })
            : h.response(200, related()),
    );

    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Not found");
    fail = false;
    await page.getByRole("button", { name: "Try again" }).click();
    await expect
        .element(page.getByRole("list", { name: "Related request steps" }))
        .toBeVisible();
});

it("a related response after the detail closed does not replace the view", async () => {
    const gate = deferred<Response>();
    const h = show(() => gate.wait());

    await expect
        .element(page.getByRole("status"))
        .toHaveTextContent("Loading recorded steps…");
    await expect.poll(() => gate.requested).toBe(true);
    h.studio.closeDetail();
    gate.resolve(h.response(200, related()));
    await new Promise((resolve) => setTimeout(resolve, 50));

    await expect
        .element(page.getByRole("status"))
        .toHaveTextContent("Loading recorded steps…");
    await expect
        .element(page.getByRole("list", { name: "Related request steps" }))
        .not.toBeInTheDocument();
});
