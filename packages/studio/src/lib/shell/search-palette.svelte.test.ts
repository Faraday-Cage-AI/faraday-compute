import { afterEach, beforeEach, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import {
    preview,
    snapshotManifest,
} from "#lib/features/data/testing/fixtures.ts";
import {
    desktop,
    renderLayout,
    resetShell,
    signedOut,
} from "#lib/shell/testing/render-shell.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import { createHarness, type Harness } from "#lib/test/studio-harness.ts";

beforeEach(async () => {
    await desktop();
});

afterEach(() => {
    resetShell();
});

function withRecords(h: Harness) {
    h.route = async (path) =>
        path === "/v1/plans"
            ? h.response(200, [
                  {
                      id: "plan-1",
                      spec: { name: "Ticket triage", kind: "sft" },
                  },
              ])
            : path === "/v1/data/workspace"
              ? h.response(200, {
                    tenant: "synthetic",
                    errors: [],
                    artifacts: [
                        {
                            id: "snap-1",
                            name: "Inventory export",
                            kind: "snapshots",
                        },
                    ],
                })
              : path === "/v1/learning/corrections"
                ? h.response(200, [
                      {
                          id: "corr-1",
                          status: "pending",
                          content: { lesson_key: "refund-policy" },
                      },
                  ])
                : path === "/v1/learning/capabilities"
                  ? h.response(200, [
                        {
                            id: "cap-1",
                            content: { name: "Support", version: 3 },
                        },
                    ])
                  : h.normal(path);
}

async function connected() {
    const h = createHarness();
    withRecords(h);
    const screen = await renderLayout(h);
    await expect.element(screen.getByText("Page content")).toBeVisible();
    return { h, screen };
}

const palette = () => page.getByRole("dialog", { name: "Search workspace" });

function pressShortcut(init: KeyboardEventInit) {
    const event = new KeyboardEvent("keydown", {
        key: "k",
        bubbles: true,
        cancelable: true,
        ...init,
    });
    document.body.dispatchEvent(event);
    return event;
}

it("asks for a connection before searching", async () => {
    const h = createHarness();
    signedOut(h);
    const screen = await renderLayout(h);
    await expect
        .element(screen.getByRole("region", { name: "Open your workspace" }))
        .toBeVisible();

    await screen.getByRole("button", { name: /Search/ }).click();
    await expect
        .element(page.getByRole("dialog", { name: "Connect to this instance" }))
        .toBeVisible();
    await expect.element(palette()).not.toBeInTheDocument();
});

it("groups pages and loaded records, at most 12, and reports no matches", async () => {
    const { screen } = await connected();
    const search = screen.getByRole("button", { name: /Search/ });
    await expect
        .element(search)
        .toHaveAttribute("aria-keyshortcuts", "Meta+K Control+K");
    await search.click();

    const input = palette().getByRole("combobox", {
        name: "Search names and IDs",
    });
    await expect.element(input).toHaveFocus();
    await expect
        .element(input)
        .toHaveAttribute("placeholder", "Search names and IDs…");
    await expect.element(palette().getByRole("option")).toHaveLength(12);
    await expect
        .element(palette().getByText("Pages", { exact: true }))
        .toBeVisible();
    await expect
        .element(palette().getByText("Plans", { exact: true }))
        .toBeVisible();

    await userEvent.fill(input, "-1");
    const options = palette().getByRole("option");
    await expect.element(options).toHaveLength(4);
    expect(
        options
            .elements()
            .map((option) => option.textContent?.replace(/\s+/g, " ").trim()),
    ).toEqual([
        "Ticket triage sft plan",
        "Inventory export snapshots",
        "refund-policy Correction",
        "Support v3 Lesson set",
    ]);
    for (const heading of ["Plans", "Data", "Corrections", "Lesson sets"])
        await expect
            .element(palette().getByText(heading, { exact: true }))
            .toBeVisible();
    await expect
        .element(palette().getByText("Pages", { exact: true }))
        .not.toBeInTheDocument();

    await userEvent.fill(input, "zzz-nothing");
    await expect
        .element(palette().getByText("No matching records."))
        .toBeVisible();
    await expect.element(palette().getByRole("option")).toHaveLength(0);
});

it("opens a page with goto after closing", async () => {
    const { screen } = await connected();
    await screen.getByRole("button", { name: /Search/ }).click();
    await userEvent.fill(palette().getByRole("combobox"), "train");
    await palette()
        .getByRole("option", { name: /Training/ })
        .click();

    await expect.element(palette()).not.toBeInTheDocument();
    await expect.poll(() => gotoCalls).toEqual(["/studio/training"]);
});

it("opens a plan in the detail view once the palette has closed", async () => {
    const { h, screen } = await connected();
    const openDetail = h.studio.openDetail.bind(h.studio);
    let openDialogs = -1;
    h.studio.openDetail = (detail) => {
        openDialogs = document.querySelectorAll(
            '[role="dialog"][data-state="open"]',
        ).length;
        openDetail(detail);
    };
    await screen.getByRole("button", { name: /Search/ }).click();
    await userEvent.fill(palette().getByRole("combobox"), "triage");
    await userEvent.keyboard("{Enter}");

    const detail = page.getByRole("dialog", { name: "Ticket triage" });
    await expect.element(detail).toBeVisible();
    await expect.element(detail.getByText("sft plan")).toBeVisible();
    expect(h.studio.detail).toEqual({
        key: "plan:plan-1",
        title: "Ticket triage",
        label: "sft plan",
        view: "plan",
        params: { id: "plan-1" },
    });
    await expect.element(palette()).not.toBeInTheDocument();
    expect(openDialogs).toBe(0);
    expect(gotoCalls).toEqual([]);
});

it("opens data, corrections and lesson sets in their views", async () => {
    const { h, screen } = await connected();
    const route = h.route;
    const snapshot = snapshotManifest({ id: "snap-1" });
    h.route = async (path, ...args) => {
        if (path === "/v1/data/artifacts/snapshots/snap-1")
            return h.response(200, {
                ...snapshot,
                source: { ...snapshot.source, name: "Inventory export" },
            });
        if (path === "/v1/data/snapshots/snap-1/preview")
            return h.response(200, preview({ id: snapshot.id }));
        return route(path, ...args);
    };
    // The opened view retitles itself once its record loads, so keep what the
    // palette asked for rather than the detail as it is later.
    const openDetail = h.studio.openDetail.bind(h.studio);
    let opened: Parameters<typeof openDetail>[0] | null = null;
    h.studio.openDetail = (detail) => {
        opened = { ...detail };
        openDetail(detail);
    };
    const open = async (query: string) => {
        opened = null;
        await screen.getByRole("button", { name: /Search/ }).click();
        await userEvent.fill(palette().getByRole("combobox"), query);
        await userEvent.keyboard("{Enter}");
        await expect.poll(() => opened).not.toBeNull();
        const detail = opened;
        if (query === snapshot.id) {
            // Exercise the loaded detail before closing the dialog.
            await expect
                .element(page.getByText("manifest.json", { exact: true }))
                .toBeVisible();
            await expect
                .element(page.getByText("records.jsonl", { exact: true }))
                .toBeVisible();
        }
        h.studio.closeDetail();
        await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
        return detail;
    };

    expect(await open("snap-1")).toEqual({
        key: "artifact:snapshots:snap-1",
        title: "Inventory export",
        label: "snapshots",
        view: "artifact",
        params: { kind: "snapshots", id: "snap-1" },
    });
    expect(await open("refund")).toEqual({
        key: "correction:corr-1",
        title: "refund-policy",
        label: "Correction",
        view: "correction",
        params: { id: "corr-1" },
    });
    expect(await open("support")).toEqual({
        key: "capability:cap-1",
        title: "Support v3",
        label: "Lesson set",
        view: "capability",
        params: { id: "cap-1" },
    });
});

it("opens with Cmd+K or Ctrl+K and starts from an empty query", async () => {
    await connected();

    const meta = pressShortcut({ metaKey: true });
    expect(meta.defaultPrevented).toBe(true);
    await expect.element(palette()).toBeVisible();
    await userEvent.fill(palette().getByRole("combobox"), "train");
    await userEvent.keyboard("{Escape}");
    await expect.element(palette()).not.toBeInTheDocument();

    pressShortcut({ ctrlKey: true, key: "K" });
    await expect.element(palette()).toBeVisible();
    await expect.element(palette().getByRole("combobox")).toHaveValue("");
    await expect.element(palette().getByRole("option")).toHaveLength(12);
});

it("ignores the shortcut while another dialog is open", async () => {
    const { h, screen } = await connected();

    h.studio.openDetail({
        key: "plan:x",
        title: "Open record",
        label: "Plan",
        view: "plan",
    });
    await expect
        .element(page.getByRole("dialog", { name: "Open record" }))
        .toBeVisible();
    expect(pressShortcut({ metaKey: true }).defaultPrevented).toBe(true);
    await expect.element(palette()).not.toBeInTheDocument();
    h.studio.closeDetail();
    await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();

    await screen.getByRole("button", { name: "Sign out" }).click();
    await expect.element(page.getByRole("alertdialog")).toBeVisible();
    pressShortcut({ ctrlKey: true });
    await expect.element(palette()).not.toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await expect.element(page.getByRole("alertdialog")).not.toBeInTheDocument();

    h.studio.connectDialogOpen = true;
    await expect
        .element(page.getByRole("dialog", { name: "Connect to this instance" }))
        .toBeVisible();
    pressShortcut({ metaKey: true });
    await expect.element(palette()).not.toBeInTheDocument();
});

it("asks for a token when the shortcut is pressed while disconnected", async () => {
    const h = createHarness();
    signedOut(h);
    const screen = await renderLayout(h);
    await expect
        .element(screen.getByRole("region", { name: "Open your workspace" }))
        .toBeVisible();

    expect(pressShortcut({ metaKey: true }).defaultPrevented).toBe(true);
    await expect
        .element(page.getByRole("dialog", { name: "Connect to this instance" }))
        .toBeVisible();
    await expect.element(palette()).not.toBeInTheDocument();
});
