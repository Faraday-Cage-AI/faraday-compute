import { afterEach, beforeEach, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import { pages } from "#lib/navigation.ts";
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
import { trainedModel } from "#lib/features/models/testing/fixtures.ts";
import {
    managedRun,
    servableRun,
    sagemakerCatalog,
} from "#lib/features/training/testing/fixtures.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";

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
                  : path === "/v1/managed-runs"
                    ? h.response(200, { items: [] })
                    : path === "/v1/managed-runs/catalog"
                      ? h.response(200, sagemakerCatalog())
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

it("shows all pages and the first record before filtering, and reports no matches", async () => {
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
    await expect
        .element(palette().getByRole("option"))
        .toHaveLength(pages.length + 1);
    await expect
        .element(palette().getByText("Pages", { exact: true }))
        .toBeVisible();
    await expect
        .element(palette().getByText("Plans", { exact: true }))
        .toBeVisible();

    await expect
        .element(palette().getByRole("option", { name: /Budgets/ }))
        .toBeInTheDocument();
    await expect
        .element(palette().getByRole("option", { name: /Ticket triage/ }))
        .toBeInTheDocument();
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
    await expect
        .element(palette().getByRole("option"))
        .toHaveLength(pages.length + 1);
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

it("opens the saved model from Overview with the keyboard and leaves the Models filters untouched", async () => {
    const { h } = await connected();
    const run = servableRun();
    run.request.name = "harbor-rl";
    run.request.recipe.method = "grpo_env";
    const model = {
        ...trainedModel(),
        name: run.request.name,
        method: "grpo_env",
    };
    h.studio.managed.items = [run];
    h.studio.modelInventory.query = "another project";
    h.studio.modelInventory.filters = { method: "sft" };
    const before = h.calls.length;
    h.route = async (path) =>
        path === "/v1/trained-models/" + model.id
            ? h.response(200, model)
            : h.normal(path);
    pressShortcut({ metaKey: true });
    await userEvent.fill(palette().getByRole("combobox"), "Harbor RL");
    await expect
        .element(
            palette().getByRole("option", { name: /harbor-rl.*Harbor RL/ }),
        )
        .toBeVisible();
    expect(h.calls).toHaveLength(before);
    await userEvent.keyboard("{Enter}");
    await expect
        .element(page.getByRole("button", { name: "View training run" }))
        .toBeVisible();
    expect(h.studio.detail?.key).toBe("trained-model:" + model.id);
    expect(h.studio.modelInventory.query).toBe("another project");
    expect(h.studio.modelInventory.filters).toEqual({ method: "sft" });
    expect(
        h.calls.slice(before).map((c) => [c.path, c.options.method ?? "GET"]),
    ).toEqual([["/v1/trained-models/" + model.id, "GET"]]);
    await expect.element(palette()).not.toBeInTheDocument();
});

it("shows an unfinished run's status and opens its progress instead of a missing export", async () => {
    const { h } = await connected();
    const run = managedRun();
    h.studio.managed.items = [run];
    h.route = async (path) =>
        path === "/v1/managed-runs/" + run.id + "?include_cases=true"
            ? h.response(200, run)
            : h.normal(path);
    pressShortcut({ ctrlKey: true });
    await userEvent.fill(palette().getByRole("combobox"), "first-run");
    await palette()
        .getByRole("option", { name: /first-run.*Training/ })
        .click();
    await expect.poll(() => h.studio.detail?.key).toBe("managed-run:" + run.id);
    expect(
        h.calls.filter((c) => c.path.startsWith("/v1/trained-models")),
    ).toHaveLength(0);
});

it("finds older models by method and normalized name without changing filters or sending the query", async () => {
    const { h } = await connected();
    const run = servableRun();
    h.studio.managed.items = Array.from({ length: 100 }, (_, i) => ({
        ...run,
        id: String(i).padStart(32, "0"),
    }));
    h.studio.modelInventory.filters = { method: "dpo" };
    const older = {
        ...trainedModel("b"),
        name: "harbor-rl",
        method: "grpo_env",
    };
    const paths: string[] = [];
    h.route = async (path) => {
        paths.push(path);
        const next = path.endsWith("&before=98");
        return h.response(200, {
            query: "",
            filters: {},
            errors: [],
            next_cursor: next ? null : 98,
            items: next
                ? [older]
                : [{ ...trainedModel(), id: h.studio.managed.items[0].id }],
        });
    };
    pressShortcut({ ctrlKey: true });
    const input = palette().getByRole("combobox");
    await userEvent.fill(input, "Harbor RL");
    await palette()
        .getByRole("option", { name: "Search older models" })
        .click();
    const match = palette().getByRole("option", { name: /harbor-rl/ });
    await expect.element(match).toBeVisible();
    await userEvent.fill(input, "grpo_env");
    await expect.element(match).toBeVisible();
    expect(paths).toEqual([
        "/v1/trained-models?limit=100&query=",
        "/v1/trained-models?limit=100&query=&before=98",
    ]);
    expect(gotoCalls).toEqual([]);
    expect(h.studio.modelInventory.filters).toEqual({ method: "dpo" });
    expect(h.studio.modelInventory.items).toHaveLength(0);
});

it("drops late history pages on close and keeps failed reads retryable", async () => {
    const { h } = await connected();
    h.studio.managed.error = "Temporarily unavailable";
    const late = deferred<Response>();
    let calls = 0;
    h.route = async () => (++calls === 1 ? late.wait() : h.response(503, {}));
    async function search() {
        pressShortcut({ ctrlKey: true });
        await userEvent.fill(palette().getByRole("combobox"), "owned-a");
        await palette()
            .getByRole("option", { name: "Search older models" })
            .click();
    }
    await search();
    await userEvent.keyboard("{Escape}");
    await expect.element(palette()).not.toBeInTheDocument();
    await search();
    late.resolve(
        h.response(200, {
            query: "",
            errors: [],
            items: [trainedModel()],
            next_cursor: null,
        }),
    );
    await expect
        .element(
            palette().getByRole("option", {
                name: "Retry loading older models",
            }),
        )
        .toBeVisible();
    await expect
        .element(palette().getByRole("option", { name: /owned-a/ }))
        .not.toBeInTheDocument();
});

it("reaches matches beyond the initial 12 rows without an API call", async () => {
    const { h } = await connected();
    h.studio.managed.items = Array.from({ length: 14 }, (_, i) => ({
        ...managedRun(),
        id: String(i).padStart(32, "0"),
    }));
    const before = h.calls.length;
    pressShortcut({ ctrlKey: true });
    await userEvent.fill(palette().getByRole("combobox"), "first-run");
    await palette().getByRole("option", { name: "Show more results" }).click();
    await expect
        .element(palette().getByRole("option", { name: /first-run/ }))
        .toHaveLength(14);
    expect(h.calls.length).toBe(before);
});
