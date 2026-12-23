import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { savedDraft } from "#lib/features/training/testing/draft-fixtures.ts";
import {
    managedRun,
    runId,
    sagemakerCatalog,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import type {
    CheckedManagedRun,
    ManagedCatalog,
} from "#lib/features/training/types.ts";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    until,
    type Harness,
} from "#lib/test/studio-harness.ts";
import "../../layout.css";
import TrainingPage from "./+page.svelte";

beforeEach(() => {
    gotoCalls.length = 0;
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const offline: ManagedCatalog = {
    available: false,
    models: [],
    reason: "Managed compute is not configured for this tenant.",
};

interface Options {
    catalog?: ManagedCatalog;
    runs?: CheckedManagedRun[];
    setup?: (h: Harness) => void;
}

async function show({ catalog = offline, runs = [], setup }: Options = {}) {
    const h = connectHarness(createHarness(), {
        artifacts: [
            { kind: "datasets", id: "da7a5e70001", name: "support" },
        ] as never,
    });
    h.studio.page = "training";
    h.studio.managed.catalog = catalog;
    h.studio.managed.items = runs;
    h.route = async (url) => {
        if (url === "/v1/managed-runs/catalog") return h.response(200, catalog);
        if (url === "/v1/managed-runs") return h.response(200, { items: runs });
        return h.normal(url);
    };
    setup?.(h);
    const context = studioContext(h.studio);
    render(TrainingPage, { context });
    render(FormHost, { context });
    await expect
        .element(page.getByRole("group", { name: "Training actions" }))
        .toBeVisible();
    return h;
}

it("keeps local reports readable without offering viewers upload or training", async () => {
    const h = await show({
        catalog: {
            available: true,
            models: [],
            execution: "local-qualification",
            local_lora: true,
        },
        setup: (h) => {
            if (h.studio.workspace)
                h.studio.workspace.workspace_role = "viewer";
            const regular = h.route;
            h.route = async (url, options) =>
                url === "/v1/local-lora"
                    ? h.response(200, {
                          ready: true,
                          recipe: {
                              train: 150,
                              cases: 48,
                              rank: 8,
                              epochs: 2,
                              steps: 100,
                              max_seconds: 600,
                          },
                          sample: [],
                      })
                    : regular(url, options);
        },
    });
    await expect.element(page.getByText("No CPU runs yet.")).toBeVisible();
    await expect
        .element(page.getByText(/Train on 150 synthetic/))
        .toBeVisible();
    for (const name of [
        "Try a sample CSV",
        "Upload and train",
        "New run",
        "Train and compare",
    ]) {
        await expect
            .element(page.getByRole("button", { name }))
            .not.toBeInTheDocument();
    }
    expect(writesOf(h.calls)).toEqual([]);
});

const tab = (name: RegExp) => page.getByRole("tab", { name });
const panel = () => page.getByRole("tabpanel");
const managedReads = (h: Harness) =>
    h.calls.filter((c) => c.path.startsWith("/v1/managed-runs")).length;

it("test_training_tabs_keep_drafts_reachable_without_compute_or_model_requests", async () => {
    const h = await show({
        setup: (h) => {
            h.studio.trainingDrafts.items = [savedDraft()] as never;
        },
    });

    await expect
        .element(page.getByRole("button", { name: "New draft" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "New run" }))
        .not.toBeInTheDocument();
    const notice = panel().getByText("Compute not connected", {
        exact: true,
    });
    const empty = page.getByRole("heading", { name: "No training runs yet" });
    await expect.element(notice).toBeVisible();
    await expect.element(empty).toBeVisible();
    expect(
        notice.element().compareDocumentPosition(empty.element()) &
            Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    await expect
        .element(page.getByRole("link", { name: "Set up compute" }))
        .toHaveAttribute("href", "/studio/deployment");
    await expect.element(tab(/^Drafts/)).toHaveTextContent("Drafts 1");

    h.studio.filter = "old-run-name";
    await page.getByRole("button", { name: "Active", exact: true }).click();
    h.studio.managed.model = "tiny";
    await tab(/^Drafts/).click();
    expect(h.studio.managed.tab).toBe("drafts");
    expect(h.studio.filter).toBe("");
    await expect
        .element(tab(/^Drafts/))
        .toHaveAttribute("aria-selected", "true");
    await expect
        .element(
            page.getByRole("button", {
                name: "support-learning",
                exact: true,
            }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("searchbox", { name: "Search drafts" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("searchbox", { name: "Search runs" }))
        .not.toBeInTheDocument();
    const reads = managedReads(h);

    await tab(/^Runs/).click();
    expect(h.studio.managed.filter).toBe("active");
    expect(h.studio.managed.model).toBe("tiny");
    await expect
        .element(page.getByRole("button", { name: "Active", exact: true }))
        .toHaveAttribute("aria-pressed", "true");

    // Drafts never read runs or the catalog on their own.
    await tab(/^Drafts/).click();
    expect(managedReads(h)).toBe(reads);
    expect(h.calls.some((c) => c.path.startsWith("/v1/trained-models"))).toBe(
        false,
    );
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("offers a new run only on the runs tab with compute, and disables it while a submission is pending", async () => {
    const h = await show({
        catalog: sagemakerCatalog({
            models: [{ name: "tiny", kind: "causal-lm", methods: ["sft"] }],
        }),
    });
    const newRun = page.getByRole("button", { name: "New run" });
    await expect.element(newRun).toBeEnabled();
    await newRun.click();
    await expect
        .element(page.getByRole("dialog", { name: "New training run" }))
        .toBeVisible();
    h.studio.closeForm();

    h.studio.managed.pending = {
        id: "x",
        body: "{}",
        path: "/v1/managed-runs",
        epoch: h.studio.epoch,
    };
    await expect.element(newRun).toBeDisabled();
    await expect
        .element(panel().getByText("Check your last submission"))
        .toBeVisible();
    await expect
        .element(panel().getByRole("button", { name: "Retry same request" }))
        .toBeVisible();
    await tab(/^Drafts/).click();
    await expect
        .element(page.getByRole("button", { name: "New draft" }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("filters runs by status, base model and name, and clears the filters", async () => {
    const first = { ...managedRun("serving"), progress: {} };
    const second = {
        ...managedRun("stopped"),
        id: "c".repeat(32),
        request: {
            name: "second-run",
            model: "other",
            recipe: { method: "dpo" },
            serving_requests: 5,
        },
    };
    const h = await show({
        catalog: sagemakerCatalog({
            models: [{ name: "tiny", kind: "causal-lm", methods: ["sft"] }],
        }),
        runs: [first, second],
    });
    const row = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await expect
        .element(panel().getByRole("group", { name: "Run status" }))
        .toBeVisible();
    await expect.element(row("All")).toHaveAttribute("aria-pressed", "true");
    await expect
        .element(
            panel().getByRole("combobox", { name: "Filter by base model" }),
        )
        .toBeVisible();
    await expect.element(row("first-run")).toBeVisible();
    await expect.element(row("second-run")).toBeVisible();

    const search = page.getByRole("searchbox", { name: "Search runs" });
    await search.fill("AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA");
    await expect.element(row("first-run")).toBeVisible();
    await expect.element(row("second-run")).not.toBeInTheDocument();
    await search.fill("");
    await expect.element(row("second-run")).toBeVisible();

    await page.getByRole("button", { name: "Active", exact: true }).click();
    await expect.element(row("second-run")).not.toBeInTheDocument();
    await page.getByRole("button", { name: "All", exact: true }).click();
    await page
        .getByRole("combobox", { name: "Filter by base model" })
        .selectOptions("other");
    await expect.element(row("first-run")).not.toBeInTheDocument();
    await page.getByRole("searchbox", { name: "Search runs" }).fill("first");
    await expect
        .element(page.getByRole("heading", { name: "No matching runs" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Clear filters" }).click();
    await expect.element(row("first-run")).toBeVisible();
    await expect.element(row("second-run")).toBeVisible();

    await row("first-run").click();
    expect(h.studio.detail).toMatchObject({
        key: `managed-run:${runId}`,
        view: "managed-run",
    });
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("offers lookup only for a complete run ID missing from the filtered list", async () => {
    const h = await show({ runs: [managedRun()] });
    const search = page.getByRole("searchbox", { name: "Search runs" });
    const lookup = page.getByRole("button", { name: "Look up run by ID" });
    const id = "BBBBBBBB-BBBB-BBBB-BBBB-BBBBBBBBBBBB";
    for (const text of [
        runId,
        id.slice(0, -1),
        id + "/stop",
        "b".repeat(31) + "g",
    ]) {
        await search.fill(text);
        await expect.element(lookup).not.toBeInTheDocument();
    }
    await search.fill(id);
    await expect.element(lookup).toBeVisible();
    expect(
        h.calls.filter((c) => c.path.includes("/" + "b".repeat(32))),
    ).toHaveLength(0);
    await lookup.click();
    expect(h.studio.detail).toMatchObject({
        view: "managed-run",
        params: { id: "b".repeat(32) },
    });
    expect(h.studio.managed.items.map((r) => r.id)).toEqual([runId]);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("shows a failed list read with a retry", async () => {
    const h = await show({
        setup: (h) => {
            h.studio.managed.error = "Training runs could not be loaded.";
        },
    });
    await expect
        .element(panel().getByText("Training runs could not be loaded."))
        .toBeVisible();
    await panel().getByRole("button", { name: "Retry" }).click();
    await expect.poll(() => h.studio.managed.error).toBe("");
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("shows each run as a card on phones", async () => {
    await page.viewport(390, 844);
    try {
        await show({
            catalog: sagemakerCatalog({
                models: [{ name: "tiny", kind: "causal-lm", methods: ["sft"] }],
            }),
            runs: [managedRun("serving")],
        });
        const table = page.getByRole("table").element();
        expect(getComputedStyle(table.querySelector("thead")!).display).toBe(
            "none",
        );
        expect(getComputedStyle(table.querySelector("tbody")!).display).toBe(
            "block",
        );
        const row = table.querySelector("tbody tr")!;
        expect(getComputedStyle(row).display).toBe("grid");
        const status = row.querySelector('td[data-label="Status"]')!;
        expect(getComputedStyle(status, "::before").content).toBe('"Status"');
    } finally {
        await page.viewport(1280, 720);
    }
});

it("only shows the cloud setup notice where it applies", async () => {
    const h = await show({
        setup: (h) => {
            h.studio.trainingDrafts.items = [
                savedDraft({ improvement_target: "local" }),
            ] as never;
        },
    });
    const notice = panel().getByText("Compute not connected", { exact: true });
    await expect.element(notice).toBeVisible();
    await tab(/^Drafts/).click();
    await expect
        .element(panel().getByText("Review local trials"))
        .toBeVisible();
    await expect.element(notice).not.toBeInTheDocument();
    h.studio.trainingDrafts.items = [
        savedDraft({ improvement_target: "aws" }),
    ] as never;
    await expect.element(panel().getByText("Review AWS trials")).toBeVisible();
    h.studio.trainingDrafts.items = [savedDraft()] as never;
    await expect.element(notice).toBeVisible();
    expect(writesOf(h.calls)).toEqual([]);
});

it("pauses background run reads while a file is open and restarts after close", async () => {
    const h = await show({ catalog: sagemakerCatalog() });
    expect(h.readTimers()).toHaveLength(1);
    await page
        .getByRole("button", { name: "Upload and train" })
        .first()
        .click();
    await expect
        .element(page.getByRole("region", { name: "Upload and train" }))
        .toBeVisible();
    expect(h.readTimers()).toHaveLength(0);
    await page.getByRole("button", { name: "Close", exact: true }).click();
    await expect.poll(() => h.readTimers().length).toBe(1);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("drops an older poll while a profile refresh reads updated permissions", async () => {
    const h = await show({
        setup(h) {
            h.studio.workspace!.workspace_role = "operator";
            h.studio.workspace!.synthetic_only = true;
        },
    });
    const old = deferred<Response>(),
        fresh = deferred<Response>();
    const prev = h.route;
    h.route = (url, opts) =>
        url.endsWith("/catalog")
            ? old.wait()
            : url.endsWith("include_workspace_policy=true")
              ? fresh.wait()
              : prev(url, opts);
    await page.getByText("Bring your own compute", { exact: true }).click();
    const priorPoll = h.tick();
    await until(() => old.requested);
    const button = page.getByRole("button", { name: "Refresh connection" });
    await button.click();
    await until(() => fresh.requested);
    expect(h.readTimers()).toHaveLength(0);
    old.resolve(h.response(200, sagemakerCatalog({ project: "stale" })));
    await priorPoll;
    expect(h.studio.managed.catalog!.project).toBeUndefined();
    fresh.resolve(
        h.response(200, {
            ...offline,
            workspace_policy: {
                tenant: "synthetic",
                workspace_role: "operator",
                synthetic_only: false,
                eval_suites: true,
            },
        }),
    );
    await expect.element(button).toBeEnabled();
    expect(h.studio.workspace!.synthetic_only).toBe(false);
    expect(h.studio.workspace!.eval_suites).toBe(true);
    await expect.poll(() => h.readTimers().length).toBe(1);
    expect(writesOf(h.calls)).toHaveLength(0);
});
