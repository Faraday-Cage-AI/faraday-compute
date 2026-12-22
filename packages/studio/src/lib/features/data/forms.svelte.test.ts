import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { loadSampleData, openBuild, openImport } from "./forms.svelte.ts";
import {
    preview,
    requested,
    sent,
    snapshot,
    snapshotId,
} from "./testing/fixtures.ts";
import type { DataArtifact, SnapshotPreview } from "./types.ts";

beforeEach(() => {
    gotoCalls.length = 0;
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const invoicesId = "b".repeat(64);
const builtId = "d".repeat(64);
const importedId = "e".repeat(64);

interface Setup {
    artifacts?: DataArtifact[];
    previews?: Record<string, SnapshotPreview>;
    build?: (h: Harness) => Response;
}

async function host({
    artifacts = [
        snapshot(),
        snapshot({ id: invoicesId, name: "invoices" }),
        snapshot({ id: "c".repeat(64), name: "traces", source_kind: null }),
    ],
    previews = {
        [snapshotId]: preview(),
        [invoicesId]: preview({
            id: invoicesId,
            suggestions: {
                input_field: "input",
                target_field: "answer",
                group_field: "entity",
                rejected_field: "rejected",
                metric: "exact_match",
            },
        }),
    },
    build,
}: Setup = {}) {
    const h = connectHarness(createHarness(), { artifacts });
    h.studio.page = "overview";
    h.route = async (url, options) => {
        const match = url.match(/^\/v1\/data\/snapshots\/(\w+)\/preview$/);
        if (match) return h.response(200, previews[match[1]]);
        if (url === "/v1/data/imports" && options.method === "POST")
            return h.response(
                201,
                snapshot({ id: importedId, name: "orders-2" }),
            );
        if (url === "/v1/data/datasets" && options.method === "POST")
            return (
                build?.(h) ??
                h.response(201, {
                    id: builtId,
                    kind: "datasets",
                    name: "evals",
                })
            );
        if (url === "/v1/data/demo" && options.method === "POST")
            return h.response(201, {});
        if (url === "/v1/data/workspace")
            return h.response(200, { ...h.studio.workspace });
        return h.normal(url);
    };
    await render(FormHost, { context: studioContext(h.studio) });
    return h;
}

const values = (h: Harness) => h.studio.form?.state?.values ?? {};

it("loads the sample once, then shows its datasets on the Data page", async () => {
    const h = await host();
    h.studio.dataTab = "snapshots";
    h.studio.filter = "orders";

    expect(await loadSampleData(h.studio)).toBe(true);

    expect(h.calls.filter((c) => c.path === "/v1/data/demo")).toHaveLength(1);
    expect(requested(h, "/v1/data/workspace")).toBe(true);
    expect(h.studio.dataTab).toBe("datasets");
    expect(h.studio.filter).toBe("");
    expect(gotoCalls).toEqual(["/studio/data"]);
    expect(h.studio.notice.message).toBe(
        "Sample source and dataset created. Both are labeled synthetic.",
    );
});

it("loading the sample sends nothing until Studio is connected", async () => {
    const h = createHarness();
    expect(await loadSampleData(h.studio)).toBe(false);
    expect(requested(h, "/v1/data/demo", "POST")).toBe(false);
});

it("imports an approved export read from a file and opens the source", async () => {
    const h = await host();
    expect(openImport(h.studio)).toBe(true);
    const form = page.getByRole("dialog", { name: "Import source" });
    await expect
        .element(form)
        .toHaveAccessibleDescription(
            "JSONL or CSV, up to 1 MiB. Import records you have permission to use.",
        );

    await form
        .getByLabelText("Source file")
        .upload(new File(["id,input\n1,Where?"], "orders.csv"));
    await expect
        .element(form.getByText("orders.csv", { exact: true }))
        .toBeVisible();
    await expect
        .element(form.getByRole("textbox", { name: "Records" }))
        .toHaveValue("id,input\n1,Where?");
    await expect
        .element(form.getByRole("combobox", { name: "Format" }))
        .toHaveValue("erp_csv");

    const fill = (name: string, value: string) =>
        form.getByRole("textbox", { name, exact: true }).fill(value);
    await fill("Source name", "orders-2");
    await fill("Project", "ops");
    await fill("Included columns", "id, input");
    await form
        .getByRole("combobox", { name: "Data origin" })
        .selectOptions("customer");
    await fill("Approved by", "Ada");
    await fill("Permission reference", "agreement-7");
    await fill("Permitted users or groups", "ops-reviewers, data-owner");
    await form
        .getByRole("checkbox", {
            name: "I have approval to use these records for training and evaluation.",
        })
        .click();
    await form.getByRole("button", { name: "Import source" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, "/v1/data/imports")).toEqual({
        name: "orders-2",
        project: "ops",
        kind: "erp_csv",
        id_field: "id",
        content: "id,input\n1,Where?",
        include_fields: ["id", "input"],
        evidence_kind: "customer",
        approved_by: "Ada",
        rights_ref: "agreement-7",
        principals: ["ops-reviewers", "data-owner"],
        approved_for_training_and_evaluation: true,
    });
    expect(h.studio.dataTab).toBe("snapshots");
    expect(gotoCalls).toEqual(["/studio/data"]);
    expect(h.studio.detail).toMatchObject({
        key: `artifact:snapshots:${importedId}`,
        title: "orders-2",
        view: "artifact",
    });
    expect(h.studio.notice.message).toBe("Source imported.");
});

it("refuses files over 1 MiB and records over the server limit", async () => {
    const h = await host();
    openImport(h.studio);
    const form = page.getByRole("dialog", { name: "Import source" });

    await form
        .getByLabelText("Source file")
        .upload(new File(["a".repeat(1048577)], "big.jsonl"));
    await expect
        .element(
            form.getByText(
                "Choose a file up to 1 MiB. Use the CLI for larger exports.",
            ),
        )
        .toBeVisible();
    await expect
        .element(form.getByRole("textbox", { name: "Records" }))
        .toHaveValue("");

    const fill = (name: string, value: string) =>
        form.getByRole("textbox", { name, exact: true }).fill(value);
    await fill("Source name", "orders-2");
    await fill("Project", "ops");
    await fill("Approved by", "Ada");
    await fill("Permission reference", "agreement-7");
    await fill("Permitted users or groups", "ops");
    await form.getByRole("checkbox", { name: /I have approval/ }).click();
    values(h).content = "a".repeat(1048577);
    await form.getByRole("button", { name: "Import source" }).click();

    await expect
        .element(form.getByRole("alert"))
        .toHaveTextContent(
            "Records must be at most 1 MiB. Use the CLI for larger exports.",
        );
    expect(requested(h, "/v1/data/imports", "POST")).toBe(false);
});

it("builds a dataset from the agreed mappings of the selected sources", async () => {
    const h = await host();
    expect(openBuild(h.studio)).toBe(true);
    const form = page.getByRole("dialog", { name: "Build dataset" });

    const orders = form.getByRole("checkbox", {
        name: `orders · ${snapshotId.slice(0, 10)} · synthetic`,
    });
    await expect.element(orders).toBeChecked();
    await expect
        .element(form.getByRole("checkbox", { name: /^traces/ }))
        .not.toBeInTheDocument();
    await expect
        .element(form.getByText(/^Suggested from up to 50 records per source/))
        .toHaveTextContent(
            "Shared fields: id (string), input (string), expected (string), entity (string).",
        );
    expect(values(h)).toMatchObject({
        input_field: "input",
        target_field: "expected",
        group_field: "entity",
        rejected_field: "",
        metric: "exact_match",
    });
    await form.getByRole("button", { name: "Preview first records" }).click();
    await expect
        .element(form.getByRole("cell", { name: "Where is order 7?" }))
        .toBeVisible();

    await form.getByRole("checkbox", { name: /^invoices/ }).click();
    await expect.poll(() => values(h).target_field).toBe("");
    expect(values(h)).toMatchObject({
        input_field: "input",
        group_field: "entity",
        rejected_field: "",
    });

    await form
        .getByRole("textbox", { name: "Expected answer field" })
        .fill("expected");
    await form.getByRole("textbox", { name: "Dataset name" }).fill("evals");
    await form
        .getByRole("combobox", { name: "Comparison metric" })
        .selectOptions("json_match");
    await form.getByRole("button", { name: "Split settings" }).click();
    await form
        .getByRole("spinbutton", { name: "Training fraction" })
        .fill("0.5");
    await form.getByRole("textbox", { name: "Split seed" }).fill("seed-2");
    await form.getByRole("button", { name: "Build dataset" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, "/v1/data/datasets")).toEqual({
        name: "evals",
        snapshot_ids: [snapshotId, invoicesId],
        input_field: "input",
        target_field: "expected",
        group_field: "entity",
        metric: "json_match",
        train_fraction: 0.5,
        dev_fraction: 0.2,
        split_seed: "seed-2",
    });
    expect(h.studio.dataTab).toBe("datasets");
    expect(gotoCalls).toEqual(["/studio/data"]);
    expect(h.studio.detail).toMatchObject({
        key: `artifact:datasets:${builtId}`,
        title: "evals",
        label: "Dataset",
    });
    expect(h.studio.notice.message).toBe("Dataset built and validated.");
});

it("starts from the chosen source, maps a rejected field and explains text-only answers", async () => {
    const h = await host({
        build: (h) =>
            h.response(422, {
                detail: "Expected answers must be bounded nonempty text.",
            }),
    });
    openBuild(h.studio, invoicesId);
    const form = page.getByRole("dialog", { name: "Build dataset" });

    await expect
        .element(form.getByRole("checkbox", { name: /^invoices/ }))
        .toBeChecked();
    await expect
        .element(form.getByRole("checkbox", { name: /^orders/ }))
        .not.toBeChecked();
    await expect.poll(() => values(h).rejected_field).toBe("rejected");
    expect(values(h).target_field).toBe("answer");
    await form.getByRole("button", { name: "Build dataset" }).click();

    await expect
        .element(form.getByRole("alert"))
        .toHaveTextContent(
            "Expected answers must be bounded nonempty text. Choose JSON structure if your expected answers are objects or arrays.",
        );
    expect(sent(h, "/v1/data/datasets")).not.toHaveProperty("split_seed");
    expect(sent(h, "/v1/data/datasets")).toMatchObject({
        snapshot_ids: [invoicesId],
        rejected_field: "rejected",
        target_field: "answer",
    });
    expect(h.calls.filter((c) => c.path === "/v1/data/datasets")).toHaveLength(
        1,
    );
});

it("asks for a source when none is selected", async () => {
    const h = await host();
    openBuild(h.studio);
    const form = page.getByRole("dialog", { name: "Build dataset" });

    await form.getByRole("checkbox", { name: /^orders/ }).click();
    await expect
        .element(form.getByText("Select a source to preview its fields."))
        .toBeVisible();
    await form.getByRole("button", { name: "Build dataset" }).click();
    await expect
        .element(form.getByRole("alert"))
        .toHaveTextContent("Select at least one source snapshot.");
    expect(requested(h, "/v1/data/datasets", "POST")).toBe(false);
});

it("says when the previews cannot be read", async () => {
    const h = await host({ previews: {} });
    h.route = async (url) =>
        url.endsWith("/preview")
            ? h.response(404, { detail: "Source snapshot not found" })
            : h.normal(url);
    openBuild(h.studio);

    await expect
        .element(
            page.getByText(
                "Source fields could not be read: Source snapshot not found",
            ),
        )
        .toBeVisible();
});

it("asks for an import before building when no source can be built from", async () => {
    const h = await host({
        artifacts: [snapshot({ source_kind: null })],
    });
    expect(openBuild(h.studio)).toBe(false);
    expect(h.studio.form).toBeNull();
    expect(h.studio.notice.message).toBe(
        "Import an ERP source or load the sample first.",
    );
});

it("renders untrusted source names and preview cells as text", async () => {
    const h = await host({
        artifacts: [snapshot({ name: "<b>orders</b>" })],
        previews: {
            [snapshotId]: preview({
                fields: [{ path: "<i>input</i>", types: ["string"] }],
                sample: [{ "<i>input</i>": "<img src=x onerror=alert(1)>" }],
            }),
        },
    });
    openBuild(h.studio);
    const form = page.getByRole("dialog", { name: "Build dataset" });

    await expect
        .element(form.getByRole("checkbox", { name: /^<b>orders<\/b> · / }))
        .toBeVisible();
    await form.getByRole("button", { name: "Preview first records" }).click();
    await expect
        .element(form.getByText("<i>input</i>", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            form.getByRole("cell", { name: "<img src=x onerror=alert(1)>" }),
        )
        .toBeVisible();
    expect(
        document.querySelector(
            "[role=dialog] img, [role=dialog] b, [role=dialog] i",
        ),
    ).toBeNull();
});
