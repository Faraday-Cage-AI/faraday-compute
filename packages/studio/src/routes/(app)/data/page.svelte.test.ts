import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import {
    dataset,
    requested,
    snapshot,
} from "#lib/features/data/testing/fixtures.ts";
import { selectDataTab } from "#lib/features/data/logic.ts";
import type { DataArtifact } from "#lib/features/data/types.ts";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import Page from "./+page.svelte";

beforeEach(async () => {
    await page.viewport(1280, 800);
});

afterEach(() => {
    vi.unstubAllGlobals();
    gotoCalls.length = 0;
});

function show(artifacts: DataArtifact[] = [snapshot(), dataset()]) {
    const h = connectHarness(createHarness(), { artifacts });
    let current = artifacts;
    h.studio.page = "data";
    h.route = async (url, options) => {
        if (url === "/v1/data/demo" && options.method === "POST") {
            current = [
                snapshot({ name: "sample-orders" }),
                dataset({ name: "sample-evals", evidence_kind: "synthetic" }),
            ];
            return h.response(201, {
                snapshot: current[0],
                dataset: current[1],
            });
        }
        if (url === "/v1/data/workspace")
            return h.response(200, {
                tenant: "synthetic",
                errors: [],
                artifacts: current,
            });
        return h.normal(url);
    };
    const context = studioContext(h.studio);
    render(Page, { context });
    render(FormHost, { context });
    return h;
}

const tab = (name: string | RegExp) => page.getByRole("tab", { name });
const panel = () => page.getByRole("tabpanel");
const search = (name = "Search sources") =>
    page.getByRole("searchbox", { name });
const project = () => page.getByRole("combobox", { name: "Filter by project" });
const summary = () =>
    page.getByRole("status").filter({ hasText: /sources?|datasets?/ });
const headers = () =>
    [
        ...document.querySelectorAll(
            '[role="tabpanel"][data-state="active"] thead th',
        ),
    ].map((th) => th.textContent?.trim());

it("test_data_project_filter_and_tab_changes_remain_local", async () => {
    const h = show([
        snapshot({ id: "s".repeat(64), name: "orders", project: "ops" }),
    ]);
    h.studio.consoleLists.data.project = "missing";

    await expect
        .element(panel().getByRole("heading", { name: "No matching records" }))
        .toBeVisible();
    await expect
        .element(panel().getByRole("heading", { name: "No sources yet" }))
        .not.toBeInTheDocument();
    await expect.element(summary()).toHaveTextContent("0 sources of 1");

    await summary().getByRole("button", { name: "Clear filters" }).click();
    expect(h.studio.consoleLists.data.project).toBe("");
    await expect
        .element(panel().getByRole("button", { name: "orders", exact: true }))
        .toBeVisible();
    await expect.element(summary()).toHaveTextContent("1 source");

    await search().fill("orders");
    await tab("Datasets 0").click();
    expect(h.studio.dataTab).toBe("datasets");
    expect(h.studio.filter).toBe("");
    await expect
        .element(panel().getByRole("heading", { name: "No datasets yet" }))
        .toBeVisible();
    await expect.element(search("Search datasets")).toHaveValue("");

    selectDataTab(h.studio, "invalid");
    expect(h.studio.dataTab).toBe("datasets");
    expect(h.studio.writes).toBe(0);
    expect(h.calls).toEqual([]);
});

it("counts each tab and lists sources and datasets with their columns", async () => {
    const h = show();

    await expect
        .element(tab("Sources 1"))
        .toHaveAttribute("aria-selected", "true");
    await expect.element(tab("Datasets 1")).toBeVisible();
    expect(headers()).toEqual(["Name", "Type", "Records", "Origin", "Actions"]);
    await expect
        .element(panel().getByText("JSONL", { exact: true }))
        .toBeVisible();
    await expect.element(panel().getByText("4", { exact: true })).toBeVisible();
    await expect
        .element(panel().getByText("synthetic", { exact: true }))
        .toBeVisible();

    await tab("Datasets 1").click();
    expect(h.studio.dataTab).toBe("datasets");
    await expect
        .poll(headers)
        .toEqual(["Name", "Train / dev / test", "Metric", "Origin", "Actions"]);
    await expect
        .element(panel().getByText("12 / 4 / 3", { exact: true }))
        .toBeVisible();
    await expect
        .element(panel().getByText("Exact text", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page
                .getByRole("group", { name: "Data actions" })
                .getByRole("button", { name: "Build dataset" }),
        )
        .toBeVisible();
});

it("filters by text and project without sending a request", async () => {
    const h = show([
        snapshot(),
        snapshot({ id: "b".repeat(64), name: "invoices", project: "finance" }),
    ]);

    await search().fill("invoices");
    await expect
        .element(panel().getByRole("button", { name: "Open invoices" }))
        .toBeVisible();
    await expect
        .element(panel().getByRole("button", { name: "Open orders" }))
        .not.toBeInTheDocument();
    await expect.element(summary()).toHaveTextContent("1 source of 2");

    await search().fill("");
    await project().selectOptions("ops");
    expect(h.studio.consoleLists.data.project).toBe("ops");
    await expect
        .element(panel().getByRole("button", { name: "Open orders" }))
        .toBeVisible();
    await expect
        .element(panel().getByRole("button", { name: "Open invoices" }))
        .not.toBeInTheDocument();

    await search().fill("bbbb");
    await expect
        .element(panel().getByRole("heading", { name: "No matching records" }))
        .toBeVisible();
    await summary().getByRole("button", { name: "Clear filters" }).click();
    expect(h.studio.filter).toBe("");
    await expect
        .element(panel().getByRole("button", { name: "Open invoices" }))
        .toBeVisible();
    await expect.element(tab("Sources 2")).toBeVisible();
    expect(h.calls).toEqual([]);
});

it("an empty workspace offers the synthetic sample, which loads the datasets", async () => {
    const h = show([]);

    await expect
        .element(panel().getByRole("heading", { name: "No sources yet" }))
        .toBeVisible();
    await expect
        .element(
            panel().getByText(
                "Import a CSV or JSONL export, or load the sample dataset.",
            ),
        )
        .toBeVisible();
    expect(h.calls).toEqual([]);
    await panel().getByRole("button", { name: "Load sample" }).click();

    await expect
        .element(tab("Datasets 1"))
        .toHaveAttribute("aria-selected", "true");
    expect(requested(h, "/v1/data/demo", "POST")).toBe(true);
    expect(h.calls.filter((c) => c.path === "/v1/data/demo")).toHaveLength(1);
    expect(requested(h, "/v1/data/workspace")).toBe(true);
    expect(gotoCalls).toEqual([]);
    expect(h.studio.notice.message).toBe(
        "Sample source and dataset created. Both are labeled synthetic.",
    );
    await expect
        .element(panel().getByRole("button", { name: "Open sample-evals" }))
        .toBeVisible();
});

it("the empty dataset tab offers to build, and import opens its form", async () => {
    const h = show([]);

    await panel().getByRole("button", { name: "Import source" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "Import source" }))
        .toBeVisible();
    h.studio.closeForm();

    await tab("Datasets 0").click();
    await expect
        .element(
            panel().getByText(
                "Select source snapshots and map the fields to create a dataset.",
            ),
        )
        .toBeVisible();
    await panel().getByRole("button", { name: "Build dataset" }).click();
    expect(h.studio.form).toBeNull();
    expect(h.studio.notice.message).toBe(
        "Import an ERP source or load the sample first.",
    );
});

it("rows open the artifact view", async () => {
    const h = show();

    await panel().getByRole("button", { name: "orders", exact: true }).click();
    expect(h.studio.detail).toEqual({
        key: `artifact:snapshots:${snapshot().id}`,
        title: "orders",
        label: "Source snapshot",
        view: "artifact",
        params: { kind: "snapshots", id: snapshot().id },
    });
    await tab("Datasets 1").click();
    await panel().getByRole("button", { name: "Open support-evals" }).click();
    expect(h.studio.detail).toMatchObject({
        key: `artifact:datasets:${dataset().id}`,
        label: "Dataset",
    });
});

it("renders untrusted names and projects as text", async () => {
    show([
        snapshot({
            name: "<img src=x onerror=alert(1)>",
            project: "<b>ops</b>",
        }),
    ]);

    await expect
        .element(
            panel().getByRole("button", {
                name: "<img src=x onerror=alert(1)>",
                exact: true,
            }),
        )
        .toBeVisible();
    await expect
        .element(panel().getByText("<b>ops</b> ·", { exact: false }))
        .toBeVisible();
    await expect
        .element(project().getByRole("option", { name: "<b>ops</b>" }))
        .toBeInTheDocument();
    expect(document.querySelector("img, b")).toBeNull();
});
