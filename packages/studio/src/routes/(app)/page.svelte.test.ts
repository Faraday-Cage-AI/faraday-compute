import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import {
    recordedRun,
    savedDraft,
} from "#lib/features/training/testing/draft-fixtures.ts";
import {
    managedRun,
    runId,
    sagemakerCatalog,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import "../layout.css";
import Overview from "./+page.svelte";

beforeEach(async () => {
    gotoCalls.length = 0;
    await page.viewport(1280, 800);
});

afterEach(() => {
    vi.unstubAllGlobals();
});

interface Options {
    connected?: boolean;
    setup?: (h: Harness) => void;
}

async function show({ connected = true, setup }: Options = {}) {
    const h = createHarness();
    if (connected) connectHarness(h);
    else h.studio.checkingSession = false;
    h.studio.page = "overview";
    setup?.(h);
    const context = studioContext(h.studio);
    render(Overview, { context });
    render(FormHost, { context });
    const details = page.getByRole("button", { name: /Workspace details/ });
    if (h.studio.managed.error) {
        await expect.element(details).toHaveAttribute("aria-expanded", "true");
    } else {
        await expect.element(details).toHaveAttribute("aria-expanded", "false");
        await details.click();
    }
    await expect
        .element(page.getByRole("group", { name: "Overview actions" }))
        .toBeVisible();
    return h;
}

/** Each stat card's label, value and note, as text. */
function stats(): string[] {
    const region = page
        .getByRole("region", { name: "Workspace summary" })
        .element();
    return [...region.children].map((card) =>
        (card.textContent ?? "").replace(/\s+/g, " ").trim(),
    );
}

const status = () =>
    page
        .getByRole("heading", { name: "Workspace status" })
        .element()
        .closest<HTMLElement>('[data-slot="card"]')!;
const statusValue = (term: string) => {
    const row = [...status().querySelectorAll("dl > div")].find(
        (div) => div.querySelector("dt")?.textContent?.trim() === term,
    );
    return row?.querySelector("dd")?.textContent?.trim();
};

it("counts datasets, runs, reports, endpoints and pending reviews from the workspace", async () => {
    const h = await show({
        setup: (h) => {
            const s = h.studio;
            s.workspace!.artifacts = [
                { kind: "datasets", id: "d1", name: "a" },
                { kind: "datasets", id: "d2", name: "b" },
                { kind: "snapshots", id: "s1", name: "c" },
            ] as never;
            s.environments = { items: [{ id: "e1" }], errors: [] };
            s.trainingDrafts.items = [savedDraft()] as never;
            s.managed.catalog = sagemakerCatalog();
            s.managed.items = [managedRun("serving")];
            s.trainingRecords.items = [recordedRun()] as never;
            s.reports = [{ id: "r1" }, { id: "r2" }] as never;
            s.environmentReports = [{ id: "w1" }] as never;
            s.endpoints = [
                { config: { name: "on" }, enabled: true },
                { config: { name: "off" }, enabled: false },
            ];
            s.corrections = [
                { id: "c1", status: "pending" },
                { id: "c2", status: "approved" },
                { id: "c3", status: "pending" },
            ];
        },
    });

    await expect
        .poll(stats)
        .toEqual([
            "Datasets 2 1 workflow environment",
            "Training runs 1 1 recorded · 1 saved draft",
            "Evaluations 3 Saved comparison reports",
            "Inference 1 Enabled endpoints · checked on request",
        ]);
    expect(statusValue("Managed training")).toBe("Connected");
    expect(statusValue("Inference")).toBe("1 enabled");
    expect(statusValue("Pending reviews")).toBe("2");
    expect(
        status().textContent?.includes(
            "Training readiness has not been checked.",
        ),
    ).toBe(false);

    await expect
        .element(page.getByRole("heading", { name: "Training runs" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { name: "Recorded cloud training" }))
        .toBeVisible();
    await page.getByRole("button", { name: "first-run", exact: true }).click();
    expect(h.studio.detail).toMatchObject({
        key: `managed-run:${runId}`,
        view: "managed-run",
    });
    h.studio.closeDetail();
    await page
        .getByRole("button", { name: "synthetic-pilot", exact: true })
        .click();
    expect(h.studio.detail).toMatchObject({ view: "training-record" });
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("shows only the five latest runs and recorded runs", async () => {
    await show({
        setup: (h) => {
            h.studio.managed.items = Array.from({ length: 7 }, (_, i) => ({
                ...managedRun("stopped"),
                id: String(i).repeat(32),
                request: {
                    name: `run-${i}`,
                    model: "tiny",
                    recipe: { method: "sft" },
                    serving_requests: 100,
                },
            }));
            h.studio.trainingRecords.items = Array.from(
                { length: 6 },
                (_, i) => ({
                    ...recordedRun({ name: `recorded-${i}` }),
                    id: String(i).repeat(32),
                }),
            ) as never;
        },
    });
    await expect
        .element(page.getByRole("button", { name: "run-4", exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "run-5", exact: true }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "recorded-4", exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "recorded-5", exact: true }))
        .not.toBeInTheDocument();
    expect(stats()[1]).toBe("Training runs 7 6 recorded · 0 saved drafts");
});

it("reports a failed run read with a dash and the read error", async () => {
    await show({
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog();
            h.studio.managed.items = [managedRun("serving")];
            h.studio.managed.error =
                "Training runs could not be loaded. Showing the last saved state.";
        },
    });
    expect(stats()[1]).toBe("Training runs — 0 recorded · 0 saved drafts");
    expect(statusValue("Managed training")).toBe("Check failed");
    await expect
        .element(
            page.getByText(
                "Training runs could not be loaded. Showing the last saved state.",
            ),
        )
        .toBeVisible();
    expect(status().textContent).toContain(
        "Training runs could not be loaded. Showing the last saved state.",
    );
});

it("names unchecked, unconfigured and local-only training", async () => {
    const h = await show();
    expect(statusValue("Managed training")).toBe("Not checked");
    await expect
        .element(page.getByText("Training readiness has not been checked."))
        .toBeVisible();

    h.studio.managed.catalog = {
        models: [],
        available: false,
        reason: "Managed compute is not configured for this tenant.",
    };
    await expect
        .poll(() => statusValue("Managed training"))
        .toBe("Not configured");
    await expect
        .element(
            page.getByText(
                "Managed compute is not configured for this tenant.",
            ),
        )
        .toBeVisible();

    h.studio.managed.catalog = sagemakerCatalog({
        execution: "local-qualification",
    });
    await expect
        .poll(() => statusValue("Managed training"))
        .toBe("Local test only");
    await expect
        .element(
            page.getByText(
                "Managed compute is not configured for this tenant.",
            ),
        )
        .not.toBeInTheDocument();
});

it("an empty workspace shows zeros and offers a first model", async () => {
    const h = await show();
    expect(stats()).toEqual([
        "Datasets 0 0 workflow environments",
        "Training runs 0 0 recorded · 0 saved drafts",
        "Evaluations 0 Saved comparison reports",
        "Inference 0 Enabled endpoints · checked on request",
    ]);
    expect(statusValue("Inference")).toBe("0 enabled");
    expect(statusValue("Pending reviews")).toBe("0");
    await expect
        .element(
            page
                .getByRole("region", { name: "Next step" })
                .getByRole("button", { name: "Upload and train" }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { name: "Recorded cloud training" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("heading", { name: "Train a model" }))
        .toBeVisible();
    await page.getByRole("button", { name: "New draft" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "New learning draft" }))
        .toBeVisible();
    h.studio.closeForm();

    await page.getByRole("button", { name: "Add training data" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "Import source" }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("lists saved drafts to continue when there are no runs", async () => {
    const h = await show({
        setup: (h) => {
            h.studio.trainingDrafts.items = [savedDraft()] as never;
        },
    });
    await expect
        .element(page.getByRole("heading", { name: "Continue a draft" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Resume support-learning" }).click();
    expect(h.studio.detail).toMatchObject({ view: "learning-draft" });
});

it("never reads as an empty workspace before the workspace connects", async () => {
    const h = await show({ connected: false });
    expect(stats()).toEqual([
        "Datasets — 0 workflow environments",
        "Training runs — 0 recorded · 0 saved drafts",
        "Evaluations — Saved comparison reports",
        "Inference — Enabled endpoints · checked on request",
    ]);
    await page.getByRole("button", { name: "Add training data" }).click();
    expect(h.studio.connectDialogOpen).toBe(true);
    await expect
        .element(page.getByRole("dialog", { name: "Import source" }))
        .not.toBeInTheDocument();
    expect(h.calls).toHaveLength(0);
});

it("quick actions and panel links go to their pages", async () => {
    const h = await show({
        setup: (h) => {
            h.studio.trainingRecords.items = [recordedRun()] as never;
        },
    });
    const quick = page.getByRole("navigation", { name: "Quick actions" });
    const link = (name: string) => page.getByRole("link", { name });
    await expect
        .element(quick.getByRole("link", { name: /^Prepare data/ }))
        .toHaveAttribute("href", "/studio/data");
    await expect
        .element(quick.getByRole("link", { name: /^Train a model/ }))
        .toHaveAttribute("href", "/studio/training");
    await expect
        .element(quick.getByRole("link", { name: /^Try inference/ }))
        .toHaveAttribute("href", "/studio/inference");
    await expect
        .element(link("View training"))
        .toHaveAttribute("href", "/studio/training");
    await expect
        .element(link("Training setup"))
        .toHaveAttribute("href", "/studio/deployment");
    await expect
        .element(link("Reviews"))
        .toHaveAttribute("href", "/studio/reviews");
    await expect
        .element(link("Compare models"))
        .toHaveAttribute("href", "/studio/evals");

    await page.getByRole("button", { name: "View recorded runs" }).click();
    expect(h.studio.managed.tab).toBe("recorded");
    expect(gotoCalls).toEqual(["/studio/training"]);
});

it("shows names as text", async () => {
    const name = '<img src=x onerror="window.__xss=1">';
    await show({
        setup: (h) => {
            h.studio.managed.items = [
                {
                    ...managedRun("serving"),
                    request: {
                        name,
                        model: "<b>tiny</b>",
                        recipe: { method: "sft" },
                        serving_requests: 100,
                    },
                },
            ];
            h.studio.trainingRecords.items = [
                recordedRun({ name: `${name}-recorded` }),
            ] as never;
        },
    });
    await expect
        .element(page.getByRole("button", { name, exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("<b>tiny</b>", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByRole("button", { name: `${name}-recorded`, exact: true }),
        )
        .toBeVisible();
    expect(document.querySelector("main img, img[src='x']")).toBeNull();
    expect(document.querySelector("b")).toBeNull();
});

it("fits a phone without horizontal scrolling", async () => {
    await page.viewport(390, 844);
    try {
        await show({
            setup: (h) => {
                h.studio.managed.items = [managedRun("serving")];
            },
        });
        const root = page
            .getByRole("region", { name: "Workspace summary" })
            .element().parentElement!;
        expect(root.scrollWidth).toBeLessThanOrEqual(root.clientWidth);
        const row = page
            .getByRole("table")
            .element()
            .querySelector("tbody tr")!;
        expect(getComputedStyle(row).display).toBe("grid");
    } finally {
        await page.viewport(1280, 800);
    }
});

it("keeps evaluation-only data out of the training shortcut", async () => {
    const h = await show({
        setup: ({ studio }) => {
            studio.managed.catalog = sagemakerCatalog({
                project: "training",
                models: [
                    { name: "small", kind: "causal-lm", methods: ["sft"] },
                ],
            });
            studio.workspace!.artifacts = [
                {
                    kind: "datasets",
                    project: "evaluation-only",
                    id: "e1",
                    name: "Evaluation",
                },
            ] as never;
        },
    });
    await expect
        .element(page.getByRole("button", { name: "New run" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Upload and train" }))
        .toBeVisible();
    h.studio.workspace!.artifacts = [
        { kind: "datasets", project: "training", id: "t1", name: "Training" },
    ] as never;
    await expect
        .element(page.getByRole("button", { name: "New run" }))
        .toBeVisible();
});
