import { afterEach, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { createHarness, deferred } from "#lib/test/studio-harness.ts";
import DetailHost from "./detail-host.svelte";
import type { DetailViewLoader } from "./detail-views.ts";

afterEach(() => {
    resetShell();
});

const plan = {
    key: "plan:p1",
    title: "Ticket triage",
    label: "sft plan",
    view: "test",
    params: { id: "p1" },
};

function renderHost(views: Record<string, DetailViewLoader>) {
    const h = createHarness();
    render(DetailHost, {
        props: { views },
        context: studioContext(h.studio),
    });
    return h;
}

it("opens with the record's label and title and renders its view", async () => {
    const view = deferred<Awaited<ReturnType<DetailViewLoader>>>();
    const h = renderHost({ test: () => view.wait() });
    h.studio.openDetail(plan);

    const dialog = page.getByRole("dialog", { name: "Ticket triage" });
    await expect.element(dialog).toBeVisible();
    await expect.element(dialog.getByText("sft plan")).toBeVisible();
    expect(
        dialog.element().querySelector('[data-slot="skeleton"]'),
    ).not.toBeNull();

    view.resolve(await import("./testing/detail-view-double.svelte"));
    await expect.element(dialog.getByText("Test view for p1")).toBeVisible();
    expect(dialog.element().querySelector('[data-slot="skeleton"]')).toBeNull();
});

it("explains when no view is registered", async () => {
    const h = renderHost({});
    h.studio.openDetail({ ...plan, view: "unknown" });

    await expect
        .element(
            page
                .getByRole("dialog", { name: "Ticket triage" })
                .getByText("This record cannot be shown here yet."),
        )
        .toBeVisible();
});

it("shows an error when the view fails to load", async () => {
    const h = renderHost({ test: () => Promise.reject(new Error("offline")) });
    h.studio.openDetail(plan);

    await expect
        .element(
            page
                .getByRole("dialog", { name: "Ticket triage" })
                .getByRole("alert"),
        )
        .toHaveTextContent("This view could not be loaded.");
});

it("closes through Studio from the close button and Escape", async () => {
    const h = renderHost({
        test: () => import("./testing/detail-view-double.svelte"),
    });
    h.studio.openDetail(plan);
    const dialog = page.getByRole("dialog", { name: "Ticket triage" });
    await expect.element(dialog.getByText("Test view for p1")).toBeVisible();

    const closing = dialog.element();
    await dialog.getByRole("button", { name: "Close" }).click();
    expect(!closing.isConnected || closing.hasAttribute("inert")).toBe(true);
    expect(h.studio.detail).toBeNull();
    await expect.element(dialog).not.toBeInTheDocument();

    h.studio.openDetail({ ...plan, key: "plan:p2", params: { id: "p2" } });
    await expect.element(dialog.getByText("Test view for p2")).toBeVisible();
    await userEvent.keyboard("{Escape}");
    expect(h.studio.detail).toBeNull();
    await expect.element(dialog).not.toBeInTheDocument();
});

it("loads the view again for another record", async () => {
    let loads = 0;
    const h = renderHost({
        test: () => {
            loads++;
            return import("./testing/detail-view-double.svelte");
        },
    });
    h.studio.openDetail(plan);
    const dialog = page.getByRole("dialog", { name: "Ticket triage" });
    await expect.element(dialog.getByText("Test view for p1")).toBeVisible();

    h.studio.openDetail({ ...plan, key: "plan:p3", params: { id: "p3" } });
    await expect.element(dialog.getByText("Test view for p3")).toBeVisible();
    expect(loads).toBe(2);
});
