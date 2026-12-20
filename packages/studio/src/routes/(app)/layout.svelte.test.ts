import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { pages } from "#lib/navigation.ts";
import {
    desktop,
    phone,
    renderLayout,
    resetShell,
    signedOut,
} from "#lib/shell/testing/render-shell.ts";
import { navigated } from "#lib/test/app-navigation.ts";
import { setRoute } from "#lib/test/app-state.ts";
import { createHarness, deferred, until } from "#lib/test/studio-harness.ts";

beforeEach(async () => {
    await desktop();
});

afterEach(() => {
    resetShell();
});

it("links every page under /studio and marks the current one", async () => {
    const h = createHarness();
    const screen = await renderLayout(h, "/training");

    for (const item of pages) {
        const link = screen.getByRole("link", {
            name: item.label,
            exact: true,
        });
        await expect
            .element(link)
            .toHaveAttribute(
                "href",
                `/studio${item.path === "/" ? "/" : item.path}`,
            );
    }
    await expect
        .element(screen.getByRole("link", { name: "Training", exact: true }))
        .toHaveAttribute("aria-current", "page");
    await expect
        .element(screen.getByRole("link", { name: "Overview", exact: true }))
        .not.toHaveAttribute("aria-current");
    await expect
        .element(screen.getByRole("link", { name: "Back to overview" }))
        .toHaveAttribute("href", "/studio/");
});

it("groups the sidebar navigation in the original order", async () => {
    const h = createHarness();
    const screen = await renderLayout(h);
    const names = (nav: string) =>
        [
            ...screen
                .getByRole("navigation", { name: nav, exact: true })
                .element()
                .querySelectorAll("a"),
        ].map((link) => link.getAttribute("aria-label"));

    expect(names("Workspace")).toEqual([
        "Overview",
        "Training",
        "Models",
        "Inference",
    ]);
    expect(names("Data and evaluation")).toEqual([
        "Data",
        "Trace inbox",
        "Environments",
        "Evaluations",
    ]);
    expect(names("Workspace settings")).toEqual([
        "Reviews",
        "Budgets",
        "Billing",
        "Deployment",
    ]);
    expect(names("Resources")).toEqual(["Developer tools"]);
    await expect.element(screen.getByText("Data & evaluation")).toBeVisible();
});

it("keeps the skip link, main landmark, brand link and API reference", async () => {
    const h = createHarness();
    const screen = await renderLayout(h);

    await expect
        .element(screen.getByRole("link", { name: "Skip to content" }))
        .toHaveAttribute("href", "#main");
    await expect
        .element(screen.getByRole("main"))
        .toHaveAttribute("id", "main");
    await expect
        .element(screen.getByRole("main"))
        .toHaveAttribute("tabindex", "-1");
    const api = screen.getByRole("link", { name: /API reference/ });
    await expect.element(api).toHaveAttribute("href", "/docs");
    await expect.element(api).toHaveAttribute("target", "_blank");
    await expect.element(api).toHaveAttribute("rel", "external noreferrer");
    await expect
        .element(screen.getByRole("link", { name: "Faraday Compute" }))
        .toHaveAttribute("href", "/studio/");
});

it("shows the gate until the workspace loads, then the page", async () => {
    const h = createHarness();
    const session = deferred<Response>();
    h.route = async (path) =>
        path === "/v1/session" ? session.wait() : h.normal(path);
    const screen = await renderLayout(h);

    const gate = screen.getByRole("region", {
        name: "Opening your workspace",
    });
    await expect.element(gate).toHaveAttribute("aria-busy", "true");
    await expect
        .element(screen.getByText("Page content"))
        .not.toBeInTheDocument();
    await expect
        .element(screen.getByText("No data loaded", { exact: true }))
        .toBeVisible();
    await expect
        .element(screen.getByRole("button", { name: "Refresh workspace" }))
        .toBeDisabled();

    session.resolve(h.normal("/v1/session"));
    await expect.element(screen.getByText("Page content")).toBeVisible();
    await expect.element(gate).not.toBeInTheDocument();
    await expect.element(screen.getByText(/^Updated \d/)).toBeVisible();
    await expect
        .element(screen.getByRole("button", { name: "Refresh workspace" }))
        .toBeEnabled();
});

it("shows the signed-in email and tenant after a company sign-in", async () => {
    const h = createHarness();
    const screen = await renderLayout(h);

    const status = screen.getByText("operator@example.com", { exact: true });
    await expect.element(status).toBeVisible();
    await expect
        .element(status.element().parentElement!)
        .toHaveAttribute(
            "title",
            "Signed in as operator@example.com · Operator",
        );
    await expect
        .element(screen.getByText("synthetic", { exact: true }))
        .toBeVisible();
    await expect
        .element(screen.getByText("Not connected"))
        .not.toBeInTheDocument();
    await expect
        .element(screen.getByRole("button", { name: "Sign out" }))
        .toBeVisible();
});

it("shows Data and Reviews counts only while a workspace is loaded", async () => {
    const h = createHarness();
    signedOut(h);
    const screen = await renderLayout(h);
    const count = (id: string) =>
        screen.container.querySelector(`[data-count="${id}"]`)?.textContent;

    await expect
        .element(screen.getByRole("button", { name: "Connect", exact: true }))
        .toBeVisible();
    expect(count("data")).toBeUndefined();
    expect(count("reviews")).toBeUndefined();
    await expect
        .element(screen.getByText("Not connected").first())
        .toBeVisible();
    await expect
        .element(screen.getByText("Workspace", { exact: true }).last())
        .toBeVisible();

    h.route = async (path) =>
        path === "/v1/data/workspace"
            ? h.response(200, {
                  tenant: "synthetic",
                  errors: [],
                  artifacts: [
                      { id: "s1", kind: "snapshots", name: "One" },
                      { id: "s2", kind: "snapshots", name: "Two" },
                      { id: "d1", kind: "datasets", name: "Set" },
                  ],
              })
            : path === "/v1/learning/corrections"
              ? h.response(200, [
                    { id: "c1", status: "pending" },
                    { id: "c2", status: "accepted" },
                ])
              : h.normal(path);
    await h.studio.connectWithToken("t".repeat(64));
    await expect.poll(() => count("data")?.trim()).toBe("2");
    expect(count("reviews")?.trim()).toBe("1");
    // A count never changes the link's name.
    await expect
        .element(screen.getByRole("link", { name: "Data", exact: true }))
        .toBeVisible();

    h.route = async (path) =>
        path === "/v1/data/workspace"
            ? h.response(200, {
                  tenant: "synthetic",
                  errors: [],
                  artifacts: [],
              })
            : h.normal(path);
    await h.studio.refresh();
    await expect.poll(() => count("data")?.trim()).toBe("0");
    expect(count("reviews")?.trim()).toBe("0");

    h.studio.disconnect();
    await expect.poll(() => count("data")).toBeUndefined();
    expect(count("reviews")).toBeUndefined();
});

it("warns about failed integrity checks and truncated lists", async () => {
    const h = createHarness();
    h.route = async (path) =>
        path === "/v1/data/workspace"
            ? h.response(200, {
                  tenant: "synthetic",
                  errors: [{ id: "a" }, { id: "b" }],
                  truncated: true,
                  artifacts: [],
              })
            : h.normal(path);
    const screen = await renderLayout(h);

    await expect
        .element(
            screen.getByText(
                "2 artifacts failed integrity checks. Inspect the local store before using them.",
            ),
        )
        .toBeVisible();
    await expect
        .element(
            screen.getByText(
                "Showing the first 200 artifacts. Use the CLI to inspect additional versions.",
            ),
        )
        .toBeVisible();
    await expect.element(screen.getByText("Page content")).toBeVisible();
});

it("shows no banners for a healthy workspace", async () => {
    const h = createHarness();
    const screen = await renderLayout(h);

    await expect.element(screen.getByText("Page content")).toBeVisible();
    await expect
        .element(screen.getByText(/failed integrity checks/))
        .not.toBeInTheDocument();
    await expect
        .element(screen.getByText(/Showing the first 200 artifacts/))
        .not.toBeInTheDocument();
});

it("refreshes the workspace from the header", async () => {
    const h = createHarness();
    const screen = await renderLayout(h);
    const refresh = screen.getByRole("button", { name: "Refresh workspace" });
    await expect.element(refresh).toBeEnabled();

    const workspace = deferred<Response>();
    h.route = async (path) =>
        path === "/v1/data/workspace" ? workspace.wait() : h.normal(path);
    await refresh.click();
    await expect.element(refresh).toBeDisabled();
    workspace.resolve(h.normal("/v1/data/workspace"));
    await expect
        .element(
            screen
                .getByRole("status")
                .filter({ hasText: "Workspace refreshed." }),
        )
        .toBeVisible();
    await expect.element(refresh).toBeEnabled();
});

it("navigating resets the page state, closes the detail view, scrolls to the top and focuses main", async () => {
    const h = createHarness();
    const screen = await renderLayout(h);
    await expect.element(screen.getByText("Page content")).toBeVisible();
    expect(h.studio.page).toBe("overview");

    h.studio.filter = "inventory";
    h.studio.selected = { type: "plan", id: "p1" };
    h.studio.openDetail({
        key: "plan:p1",
        title: "Plan one",
        label: "sft plan",
        view: "plan",
    });
    await expect
        .element(screen.getByRole("dialog", { name: "Plan one" }))
        .toBeVisible();

    const scroll = vi
        .spyOn(window, "scrollTo")
        .mockImplementation(() => undefined);
    setRoute("/reviews");
    navigated();
    expect(scroll).toHaveBeenCalledWith({
        top: 0,
        left: 0,
        behavior: "instant",
    });
    scroll.mockRestore();
    expect(h.studio.page).toBe("reviews");
    expect(h.studio.filter).toBe("");
    expect(h.studio.selected).toBeNull();
    expect(h.studio.detail).toBeNull();
    await expect
        .element(screen.getByRole("dialog", { name: "Plan one" }))
        .not.toBeInTheDocument();
    await expect.element(screen.getByRole("main")).toHaveFocus();
});

it("stacks a requested form above the detail view", async () => {
    const h = createHarness();
    const screen = await renderLayout(h);
    await expect.element(screen.getByText("Page content")).toBeVisible();
    h.studio.openDetail({
        key: "plan:p1",
        title: "Plan one",
        label: "sft plan",
        view: "plan",
    });
    const detail = page.getByRole("dialog", { name: "Plan one" });
    await expect.element(detail).toBeVisible();

    const onClose = vi.fn();
    expect(
        h.studio.openForm({
            title: "Approve plan",
            fields: [],
            submitLabel: "Approve",
            onSubmit: vi.fn(),
            onClose,
        }),
    ).toBe(true);
    const form = page.getByRole("dialog", { name: "Approve plan" });
    await expect.element(form).toBeVisible();

    await page.getByRole("button", { name: "Cancel" }).click();
    await expect.element(form).not.toBeInTheDocument();
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(h.studio.form).toBeNull();
    await expect.element(detail).toBeVisible();
});

it("sets the current page before starting the session", async () => {
    const h = createHarness();
    await renderLayout(h, "/models");
    expect(h.studio.page).toBe("models");
    await until(() => h.studio.workspace !== null);
});

it("opens and closes the phone navigation from the header", async () => {
    await phone();
    const h = createHarness();
    const screen = await renderLayout(h, "/data");
    const toggle = screen.getByRole("button", { name: "Toggle navigation" });

    await expect.element(toggle).toHaveAttribute("aria-expanded", "false");
    await expect
        .element(screen.getByRole("link", { name: "Training", exact: true }))
        .not.toBeInTheDocument();
    await toggle.click();
    const sheet = page.getByRole("dialog", { name: "Navigation" });
    await expect.element(sheet).toBeVisible();
    await expect.element(toggle).toHaveAttribute("aria-expanded", "true");
    await expect
        .element(sheet.getByRole("link", { name: "Data", exact: true }))
        .toHaveAttribute("aria-current", "page");

    setRoute("/training");
    navigated();
    await expect.element(sheet).not.toBeInTheDocument();
    await expect.element(toggle).toHaveAttribute("aria-expanded", "false");
});

function pagedHarness() {
    const h = createHarness();
    const inventory = "d".repeat(64);
    const workspace = {
        tenant: "synthetic",
        inventory,
        total: 3,
        errors: [],
        artifacts: [{ kind: "datasets", id: "first" }],
        offset: 0,
        next_offset: 1,
        truncated: true,
    };
    const second = {
        ...workspace,
        offset: 1,
        next_offset: null,
        truncated: false,
        errors: [{ kind: "snapshots", id: "failed" }],
        artifacts: [{ kind: "snapshots", id: "next" }],
    };
    const reply = deferred<Response>();
    h.route = async (path) =>
        path === "/v1/data/workspace"
            ? h.response(200, { ...workspace })
            : path === "/v1/data/workspace?offset=1&inventory=" + inventory
              ? reply.wait()
              : h.normal(path);
    return { h, second, reply };
}

it("appends verified pages once and reports failures from later pages", async () => {
    const { h, reply, second } = pagedHarness();
    const screen = await renderLayout(h);
    await screen.getByRole("button", { name: "Load more data" }).click();
    await expect
        .element(screen.getByRole("button", { name: "Loading…" }))
        .toBeDisabled();
    reply.resolve(h.response(200, second));
    await expect
        .element(screen.getByText(/failed integrity checks/))
        .toBeVisible();
    expect(h.studio.workspace?.artifacts?.map((row) => row.id)).toEqual([
        "first",
        "next",
    ]);
    await expect
        .element(screen.getByRole("button", { name: "Load more data" }))
        .not.toBeInTheDocument();
});

it("keeps saved data intact when a page no longer matches the workspace", async () => {
    const { h, reply, second } = pagedHarness();
    const screen = await renderLayout(h);
    await screen.getByRole("button", { name: "Load more data" }).click();
    reply.resolve(h.response(200, { ...second, inventory: "a".repeat(64) }));
    await expect
        .element(screen.getByText(/Couldn't load more data/))
        .toBeVisible();
    expect(h.studio.workspace?.artifacts?.length).toBe(1);
    await screen.getByRole("button", { name: "Refresh data" }).click();
    await expect
        .element(screen.getByRole("button", { name: "Load more data" }))
        .toBeEnabled();
});

it("discards pages that arrive after refreshing the workspace", async () => {
    const { h, reply, second } = pagedHarness();
    const screen = await renderLayout(h);
    await screen.getByRole("button", { name: "Load more data" }).click();
    h.route = async (path) => h.normal(path);
    await h.studio.refresh();
    reply.resolve(h.response(200, second));
    await expect
        .element(screen.getByRole("button", { name: "Loading…" }))
        .not.toBeInTheDocument();
    expect(h.studio.workspace?.artifacts).toEqual([]);
});
