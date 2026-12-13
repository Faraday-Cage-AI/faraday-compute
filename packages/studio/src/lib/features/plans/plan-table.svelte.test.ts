import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import PlanTable from "./plan-table.svelte";
import { plan, schemas } from "./testing/fixtures.ts";
import type { Plan, PlanKind } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

function show(
    plans: Plan[],
    props: {
        showKind?: boolean;
        createKind?: PlanKind;
        emptyNote?: string;
    } = {},
    filter = "",
) {
    const h = connectHarness(createHarness());
    h.studio.schemas = schemas();
    h.studio.filter = filter;
    const context = studioContext(h.studio);
    render(PlanTable, { props: { plans, ...props }, context });
    render(FormHost, { context });
    return h;
}

it("lists each plan's name, short ID, type, state and creation date", async () => {
    show(
        [
            plan(),
            plan({
                id: "5e7e000001cd",
                status: "submitted",
                spec: { kind: "model", name: "chat" },
            }),
        ],
        { showKind: true },
    );

    await expect
        .element(page.getByRole("row").first())
        .toHaveTextContent(/^Name\s*Type\s*State\s*Created\s*Actions$/);
    const cells = (row: number) =>
        page.getByRole("row").nth(row).getByRole("cell");
    await expect.element(cells(1).nth(0)).toHaveTextContent("support-tune");
    await expect.element(cells(1).nth(0)).toHaveTextContent("9a7e000001");
    await expect.element(cells(1).nth(1)).toHaveTextContent("training");
    await expect.element(cells(1).nth(2)).toHaveTextContent("draft");
    await expect.element(cells(1).nth(3)).not.toBeEmptyDOMElement();
    await expect.element(cells(2).nth(1)).toHaveTextContent("model");
    await expect.element(cells(2).nth(2)).toHaveTextContent("submitted");
});

it("leaves out the type column unless asked", async () => {
    show([plan()]);

    await expect
        .element(page.getByRole("row").first())
        .toHaveTextContent(/^Name\s*State\s*Created\s*Actions$/);
});

it("opens a plan from its name and from Open", async () => {
    const h = show([plan()]);
    const expected = {
        key: "plan:9a7e000001ab",
        title: "support-tune",
        label: "training plan",
        view: "plan",
        params: { id: "9a7e000001ab" },
    };

    await page
        .getByRole("button", { name: "support-tune", exact: true })
        .click();
    expect(h.studio.detail).toEqual(expected);

    h.studio.closeDetail();
    await page.getByRole("button", { name: "Open support-tune" }).click();
    expect(h.studio.detail).toEqual(expected);
});

it("shows the page's note when there are no plans", async () => {
    show([], { emptyNote: "No evaluations yet." });

    await expect.element(page.getByText("No evaluations yet.")).toBeVisible();
    await expect
        .element(page.getByRole("heading", { name: "No plans yet" }))
        .not.toBeInTheDocument();
});

it("says when the filter matches no plan", async () => {
    show([], { emptyNote: "No evaluations yet.", createKind: "model" }, "zzz");

    await expect
        .element(page.getByRole("heading", { name: "No matching plans" }))
        .toBeVisible();
    await expect
        .element(page.getByText("Try another name or ID."))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Create plan" }))
        .not.toBeInTheDocument();
});

it("offers a new plan of the given kind from the empty state", async () => {
    show([], { createKind: "model" });

    await expect
        .element(page.getByRole("heading", { name: "No plans yet" }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Create a plan to review its configuration and Kubernetes resources.",
            ),
        )
        .toBeVisible();
    await page.getByRole("button", { name: "Create plan" }).click();

    await expect
        .element(page.getByRole("dialog", { name: "New serving plan" }))
        .toBeVisible();
});

it("offers no new plan without a kind", async () => {
    show([]);

    await expect
        .element(page.getByRole("heading", { name: "No plans yet" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Create plan" }))
        .not.toBeInTheDocument();
});

it("renders untrusted plan names as text", async () => {
    const name = "<b>tune</b><img src=x onerror=alert(1)>";
    const h = show([plan({ spec: { name } })], { showKind: true });

    await expect.element(page.getByText(name, { exact: true })).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: `Open ${name}` }))
        .toBeVisible();
    expect(document.querySelector("table b, table img")).toBeNull();

    await page.getByRole("button", { name: `Open ${name}` }).click();
    expect(h.studio.detail?.title).toBe(name);
});
