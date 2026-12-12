import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { createHarness } from "#lib/test/studio-harness.ts";
import SourcePermissionNote from "./source-permission-note.svelte";
import type { SourceEligibility } from "./source-permission.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

async function show(status: SourceEligibility | null) {
    const h = createHarness();
    const view = await render(SourcePermissionNote, {
        props: { status },
        context: studioContext(h.studio),
    });
    return { h, view };
}

const blocked = (
    traces: SourceEligibility["traces"] = [],
): SourceEligibility => ({
    state: "blocked",
    usable: false,
    reason: "A source trace was withdrawn.",
    traces,
    expires_at: "2026-12-31T00:00:00+00:00",
});

it("renders nothing without a status", async () => {
    const { view } = await show(null);

    expect(view.container.textContent?.trim()).toBe("");
    expect(view.container.querySelector("[role]")).toBeNull();
});

it("a blocked source is an alert with its reason, expiry and traces to review", async () => {
    const { h } = await show(
        blocked([
            { id: "tr-approved", state: "approved" },
            { id: "tr-1", state: "withdrawn" },
            { id: "tr-2", state: "pending" },
        ]),
    );

    const alert = page.getByRole("alert");
    await expect
        .element(alert)
        .toHaveTextContent("Source permission needs attention");
    await expect
        .element(alert)
        .toHaveTextContent("A source trace was withdrawn.");
    await expect.element(alert).toHaveTextContent("Earliest source expiry:");
    await expect
        .element(alert)
        .toHaveTextContent("Checked again before new use.");
    await expect.element(alert).toHaveAttribute("data-source-state", "blocked");
    const review = page.getByRole("button", { name: "Review source trace" });
    await expect.poll(() => review.elements().length).toBe(2);
    await expect
        .element(page.getByText(/source traces need attention/))
        .not.toBeInTheDocument();

    await review.first().click();
    expect(h.studio.detail).toEqual({
        key: "trace-impact:tr-1",
        title: "Where this trace is used",
        label: "Source permissions",
        view: "trace-impact",
        params: { id: "tr-1" },
    });
});

it("links three traces and counts the rest", async () => {
    await show(
        blocked(
            ["a", "b", "c", "d", "e"].map((id) => ({ id, state: "withdrawn" })),
        ),
    );

    const review = page.getByRole("button", { name: "Review source trace" });
    await expect.poll(() => review.elements().length).toBe(3);
    await expect
        .element(page.getByText("5 source traces need attention."))
        .toBeVisible();
});

it("an eligible source is a note without an alert", async () => {
    await show({
        state: "eligible",
        usable: true,
        reason: "Every source trace is approved for training.",
        traces: [{ id: "tr-1", state: "approved" }],
    });

    const note = page.getByRole("note");
    await expect.element(note).toHaveTextContent("Source permissions checked");
    await expect
        .element(note)
        .toHaveTextContent("Every source trace is approved for training.");
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Review source trace" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText(/Earliest source expiry/))
        .not.toBeInTheDocument();
});

it("an independent import says so", async () => {
    await show({
        state: "independent",
        usable: true,
        reason: "This copy was imported without source traces.",
    });

    await expect
        .element(page.getByRole("note"))
        .toHaveTextContent("Independent import");
});
