import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import {
    compareEnvironment,
    startModelComparison,
} from "#lib/features/environments/comparisons/actions.ts";
import CliView from "#lib/features/environments/list/cli-view.svelte";
import { openEnvironmentCli } from "#lib/features/environments/list/actions.ts";
import {
    comparison,
    environment,
    environments,
} from "#lib/features/environments/list/testing/fixtures.ts";
import type { WorkflowEnvironmentSummary } from "#lib/features/environments/list/list.ts";
import type { EnvironmentReport } from "#lib/features/environments/types.ts";
import { planTraceEnvironment } from "#lib/features/traces/detail/actions.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import Page from "./+page.svelte";

vi.mock("#lib/features/environments/comparisons/actions.ts", () => ({
    startModelComparison: vi.fn(),
    compareEnvironment: vi.fn(() => true),
    showEnvironmentPreview: vi.fn(),
}));
vi.mock("#lib/features/traces/detail/actions.ts", () => ({
    planTraceEnvironment: vi.fn(() => true),
    openRecordTrace: vi.fn(() => true),
}));

beforeEach(async () => {
    await page.viewport(1280, 800);
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.mocked(startModelComparison).mockClear();
    vi.mocked(compareEnvironment).mockClear();
    vi.mocked(planTraceEnvironment).mockClear();
});

interface Setup {
    items?: WorkflowEnvironmentSummary[];
    reports?: EnvironmentReport[];
    worker?: Record<string, unknown> | null;
    errors?: unknown[];
}

function show({
    items = [],
    reports = [],
    worker = null,
    errors = [],
}: Setup = {}) {
    const h = connectHarness(createHarness());
    let saved = environments(items, errors);
    Object.assign(h.studio, {
        page: "environments",
        environments: saved,
        environmentReports: reports,
        environmentWorker: worker,
    });
    h.route = async (url, options) => {
        if (url === "/v1/environments/company-example") {
            if (options.method === "POST") {
                saved = environments([
                    environment("dated004", "company-snapshots"),
                ]);
                return h.response(201, {
                    id: "dated004",
                    spec: { name: "company-snapshots" },
                });
            }
            return h.response(200, {
                question: "How many engineers work at our company?",
                points: [
                    { date: "2026-11-15", value: 100 },
                    { date: "2026-12-15", value: 103 },
                ],
                companies: 24,
                tasks: 192,
            });
        }
        if (url === "/v1/environments/example" && options.method === "POST") {
            saved = environments([environment("ex4mple0001", "sample-flow")]);
            return h.response(201, {
                id: "ex4mple0001",
                spec: { name: "sample-flow" },
            });
        }
        if (url === "/v1/environments/imports" && options.method === "POST") {
            saved = environments([
                environment("1mp0rted0001", "orders", "customer"),
            ]);
            return h.response(201, {
                id: "1mp0rted0001",
                spec: { name: "orders" },
            });
        }
        if (url === "/v1/environments") return h.response(200, saved);
        if (url === "/v1/environments/example-file")
            return h.response(200, { content: '{"task":"x"}\n' });
        if (url === "/v1/environments/worker")
            return h.response(200, {
                running: true,
                accepting: false,
                active: 1,
                queued: 0,
                available_slots: 0,
                max_active: 1,
                checked_at: "2026-12-10T00:00:00Z",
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
const summary = () =>
    page
        .getByRole("status")
        .filter({ hasText: /\d+ (environments?|comparisons?)/ });
const help = () =>
    page.getByRole("button", { name: "Import help and runner status" });
const headers = () =>
    [
        ...document.querySelectorAll(
            '[role="tabpanel"][data-state="active"] thead th',
        ),
    ].map((th) => th.textContent?.trim());
const requested = (h: Harness, path: string, method = "GET") =>
    h.calls.some(
        (c) => c.path === path && (c.options.method ?? "GET") === method,
    );

it("test_environment_filters_keep_blocked_records_visible_and_escape_names", async () => {
    const h = show({
        items: [
            environment("a", "erp-review"),
            environment("b", "<script>", "customer", false),
        ],
    });

    await page
        .getByRole("searchbox", { name: "Search environments" })
        .fill("ERP");
    await expect.element(summary()).toHaveTextContent("2 environments of 2");
    await page
        .getByRole("combobox", { name: "Filter by data origin" })
        .selectOptions("customer");
    expect(h.studio.consoleLists.environments.origin).toBe("customer");

    const name = panel().getByRole("button", { name: "<script>", exact: true });
    await expect.element(name).toBeVisible();
    expect(document.querySelector("tbody script")).toBeNull();
    await expect
        .element(panel().getByText("Source blocked", { exact: true }))
        .toBeVisible();
    const compare = panel().getByRole("button", { name: "Compare <script>" });
    await expect.element(compare).toBeDisabled();
    await expect
        .element(compare)
        .toHaveAttribute(
            "title",
            "Review source permissions before using this copy",
        );
    await name.click();
    expect(h.studio.detail).toEqual({
        key: "environment:b",
        title: "<script>",
        label: "Workflow environment",
        view: "environment",
        params: { id: "b" },
    });
    h.studio.closeDetail();

    await page
        .getByRole("searchbox", { name: "Search environments" })
        .fill("missing");
    await expect
        .element(
            panel().getByRole("heading", { name: "No matching environments" }),
        )
        .toBeVisible();
    await expect
        .element(panel().getByRole("button", { name: "Try an example" }))
        .not.toBeInTheDocument();

    await summary().getByRole("button", { name: "Clear filters" }).click();
    expect(h.studio.filter).toBe("");
    expect(h.studio.consoleLists.environments.origin).toBe("");
    await expect.element(summary()).toHaveTextContent("2 environments");
    await expect
        .element(
            panel().getByRole("button", { name: "erp-review", exact: true }),
        )
        .toBeVisible();
    expect(h.calls).toEqual([]);
});

it("test_comparison_search_and_status_do_not_treat_partial_runs_as_success", async () => {
    const h = show({
        items: [environment("a", "order-review")],
        reports: [
            comparison("running", "a", "running"),
            comparison("partial", "a", "interrupted"),
            comparison("done", "a"),
        ],
    });

    await tab("Comparisons 3").click();
    expect(h.studio.consoleLists.environments.tab).toBe("comparisons");
    await expect
        .poll(headers)
        .toEqual(["Environment", "Status", "Models", "Responses", "Created"]);
    await page
        .getByRole("searchbox", { name: "Search comparisons" })
        .fill("order-review");
    await page
        .getByRole("combobox", { name: "Filter by comparison status" })
        .selectOptions("finished");

    await expect.element(summary()).toHaveTextContent("2 comparisons of 3");
    await expect
        .element(panel().getByText("interrupted", { exact: true }))
        .toBeVisible();
    await expect
        .element(panel().getByText("synthetic", { exact: true }).first())
        .toBeVisible();
    await expect
        .element(panel().getByText("20 / up to 24").first())
        .toBeVisible();
    await expect
        .element(panel().getByText("running", { exact: true }))
        .not.toBeInTheDocument();
    expect(panel().element().textContent).not.toMatch(
        /passed|release approved/,
    );

    await panel().getByRole("button", { name: "order-review" }).first().click();
    expect(h.studio.detail).toMatchObject({
        key: "environment-report:partial",
        view: "environment-report",
    });
    expect(h.calls).toEqual([]);
});

it("saved environments come before the closed import help", async () => {
    show({
        items: [
            {
                id: "a".repeat(64),
                name: "private-example",
                evidence_kind: "synthetic",
                counts: { train: 32, dev: 12, test: 16 },
                tool_names: ["erp.lookup"],
            },
        ],
    });

    const row = panel().getByRole("button", {
        name: "private-example",
        exact: true,
    });
    await expect.element(row).toBeVisible();
    await expect.element(help()).toHaveAttribute("aria-expanded", "false");
    expect(
        row.element().compareDocumentPosition(help().element()) &
            Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    await expect
        .element(panel().getByText("32 / 12 / 16", { exact: true }))
        .toBeVisible();
    await expect
        .element(panel().getByText("erp.lookup", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "CLI commands" }))
        .not.toBeInTheDocument();
});

it("an empty list offers the synthetic example, which opens the new environment", async () => {
    const h = show();

    await expect
        .element(panel().getByRole("heading", { name: "No environments yet" }))
        .toBeVisible();
    await expect
        .element(
            panel().getByText(
                "Start with reviewed traces or a sample workflow.",
            ),
        )
        .toBeVisible();
    await panel().getByRole("button", { name: "Try an example" }).click();

    await expect
        .poll(() => h.studio.detail)
        .toEqual({
            key: "environment:ex4mple0001",
            title: "sample-flow",
            label: "Workflow environment",
            view: "environment",
            params: { id: "ex4mple0001" },
        });
    expect(requested(h, "/v1/environments/example", "POST")).toBe(true);
    expect(h.studio.notice.message).toBe(
        "Synthetic environment ready. No model or live system was called.",
    );
    await expect.element(tab("Environments 1")).toBeVisible();
});

it("imports reviewed traces and opens the built environment", async () => {
    const h = show();

    await page.getByRole("button", { name: "Import", exact: true }).click();
    await page.getByRole("menuitem", { name: "Import JSONL" }).click();
    const form = page.getByRole("dialog", {
        name: "Import reviewed workflow traces",
    });
    await expect.element(form).toBeVisible();
    await form
        .getByRole("textbox", { name: "Environment name" })
        .fill("orders");
    await form.getByRole("textbox", { name: "JSONL records" }).fill('{"a":1}');
    await form.getByRole("textbox", { name: "Project" }).fill("ops");
    await form
        .getByRole("textbox", { name: "Source reference" })
        .fill("export-1");
    await form.getByRole("textbox", { name: "Data-use approver" }).fill("Ada");
    await form.getByRole("textbox", { name: "Approval reference" }).fill("dpa");
    await form
        .getByRole("textbox", { name: "Permitted people or services" })
        .fill("svc-a, bob");
    await form.getByRole("checkbox").click();
    await form.getByRole("button", { name: "Build environment" }).click();
    await expect.element(form).not.toBeInTheDocument();

    const call = h.calls.find((c) => c.path === "/v1/environments/imports");
    expect(JSON.parse(String(call?.options.body))).toEqual({
        name: "orders",
        format: "tasks",
        content: '{"a":1}',
        evidence_kind: "customer",
        source_ref: "export-1",
        policy: {
            tenant: "synthetic",
            project: "ops",
            principals: ["svc-a", "bob"],
            allowed_uses: ["training", "evaluation"],
            approved_by: "Ada",
            rights_ref: "dpa",
        },
    });
    expect(h.studio.detail).toMatchObject({
        key: "environment:1mp0rted0001",
        title: "orders",
    });
    expect(h.studio.notice.message).toBe(
        "Environment built. Training and evaluation groups are separate.",
    );
});

it("downloads the example JSONL from the import menu and the help", async () => {
    const h = show();

    await page.getByRole("button", { name: "Import", exact: true }).click();
    await page.getByRole("menuitem", { name: "Get example JSONL" }).click();
    await expect.poll(() => h.downloads.length).toBe(1);
    expect(h.downloads[0].filename).toBe("workflow-example.jsonl");
    expect(h.downloads[0].blob.type).toBe("application/x-ndjson");
    expect(await h.downloads[0].blob.text()).toBe('{"task":"x"}\n');

    await help().click();
    await page
        .getByRole("button", { name: "Get example JSONL", exact: true })
        .click();
    await expect.poll(() => h.downloads.length).toBe(2);
    expect(h.studio.notice.message).toBe(
        "Export prepared: workflow-example.jsonl",
    );
});

it("the help shows the runner status, refreshes it and opens the CLI commands", async () => {
    const h = show({
        worker: {
            running: false,
            checked_at: "2026-12-10T00:00:00Z",
        },
    });

    await help().click();
    await expect
        .element(
            page.getByText(
                "Tools use recorded results. Unrecorded actions are coverage gaps; live systems are not called.",
            ),
        )
        .toBeVisible();
    const card = page.getByRole("region", { name: "Comparison availability" });
    await expect
        .element(card)
        .toHaveAttribute("data-worker-state", "unavailable");
    await expect
        .element(card.getByText("Comparisons are unavailable"))
        .toBeVisible();

    await card.getByRole("button", { name: "Refresh status" }).click();
    await expect.element(card).toHaveAttribute("data-worker-state", "full");
    await expect
        .element(card.getByText("Comparison queue is full"))
        .toBeVisible();
    await expect
        .element(
            card.getByText(
                "1 in progress · 0 waiting · 0 of 1 slots available",
            ),
        )
        .toBeVisible();
    expect(requested(h, "/v1/environments/worker")).toBe(true);

    await page.getByRole("button", { name: "CLI commands" }).click();
    expect(h.studio.detail).toEqual({
        key: "environment-cli",
        title: "Workflow environments",
        label: "CLI",
        view: "environment-cli",
    });
});

it("a failed worker read leaves no status instead of an error", async () => {
    const h = show({ worker: { running: true, accepting: true } });
    h.route = async (url) =>
        url === "/v1/environments/worker"
            ? h.response(503, { detail: "down" })
            : h.normal(url);

    await help().click();
    await page.getByRole("button", { name: "Refresh status" }).click();
    await expect
        .element(page.getByText("Comparisons are unavailable"))
        .toBeVisible();
    expect(h.studio.environmentWorker).toBeNull();
    expect(h.studio.notice.error).toBe(false);
});

it("page actions start a comparison or build from reviewed traces", async () => {
    const h = show({ items: [environment("a", "orders")] });

    await page.getByRole("button", { name: "Use reviewed traces" }).click();
    expect(planTraceEnvironment).toHaveBeenCalledWith(h.studio);
    await panel().getByRole("button", { name: "Compare orders" }).click();
    expect(compareEnvironment).toHaveBeenCalledWith(h.studio, "a", {});

    await tab("Comparisons 0").click();
    await expect
        .element(panel().getByRole("heading", { name: "No comparisons yet" }))
        .toBeVisible();
    await panel().getByRole("button", { name: "Benchmark models" }).click();
    await page
        .getByRole("group", { name: "Environments actions" })
        .getByRole("button", { name: "New comparison" })
        .click();
    expect(startModelComparison).toHaveBeenCalledTimes(2);
    expect(vi.mocked(startModelComparison).mock.calls[0][0]).toBe(h.studio);
});

it("tab changes clear the text filter and ignore unknown tabs", async () => {
    const h = show({ items: [environment("a", "orders")] });

    await page
        .getByRole("searchbox", { name: "Search environments" })
        .fill("x");
    await tab("Comparisons 0").click();
    expect(h.studio.filter).toBe("");
    await expect
        .element(page.getByRole("searchbox", { name: "Search comparisons" }))
        .toHaveValue("");
    await tab("Environments 1").click();
    expect(h.studio.consoleLists.environments.tab).toBe("environments");
});

it("says when environments failed integrity checks or the list is truncated", async () => {
    const h = show({ items: [environment("a", "orders")], errors: ["bad"] });
    h.studio.environments = {
        ...h.studio.environments,
        truncated: true,
    };

    await expect
        .element(
            page.getByText(
                "Some environments failed integrity checks and are unavailable.",
            ),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Showing the first 200 packages. Use the CLI to inspect more versions.",
            ),
        )
        .toBeVisible();
});

it("the CLI view lists the environment commands", async () => {
    const h = createHarness();
    openEnvironmentCli(h.studio);
    render(CliView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });

    await expect
        .element(
            page
                .getByText(/faraday env benchmark ENV_ID --model baseline/)
                .first(),
        )
        .toBeVisible();
    await expect
        .element(page.getByText(/faraday env stop RUN_ID/))
        .toBeVisible();
    await expect
        .element(page.getByText(/CLI benchmark --run is synchronous\./))
        .toBeVisible();
});

it("previews the two snapshots before creating dated tasks in the current project", async () => {
    const h = show();
    h.studio.managed.catalog = {
        models: [],
        available: true,
        project: "inventory",
    };
    const panel = page.getByRole("region", { name: "Dated records" });
    const path = "/v1/environments/company-example";
    await panel.getByRole("button", { name: "Preview example" }).click();
    await expect.element(panel.getByText("100", { exact: true })).toBeVisible();
    await expect.element(panel.getByText("103", { exact: true })).toBeVisible();
    expect(requested(h, path, "POST")).toBe(false);
    await panel.getByRole("button", { name: "Hide example" }).click();
    await panel.getByRole("button", { name: "Preview example" }).click();
    await panel.getByRole("button", { name: "Create environment" }).click();
    await expect.poll(() => h.studio.detail?.params?.id).toBe("dated004");
    const requests = h.calls.filter((c) => c.path === path);
    expect(requests).toHaveLength(2);
    expect(JSON.parse(String(requests[1].options.body))).toEqual({
        project: "inventory",
    });
    expect(requested(h, "/v1/managed-runs", "POST")).toBe(false);
});

it("builds the synthetic order fixture in the active project without requesting compute", async () => {
    const h = show();
    h.studio.managed.catalog = {
        available: true,
        project: "inventory",
        models: [],
        training_options: [{ method: "sft_env", models: ["tiny"] }],
    };
    await expect
        .element(page.getByText("Train an order lookup model"))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "Import", exact: true }).click();
    expect(requested(h, "/v1/environments/imports", "POST")).toBe(false);
    await page
        .getByRole("menuitem", {
            name: "Import example · 160 synthetic orders",
        })
        .click();
    await expect.poll(() => h.studio.detail?.params?.id).toBe("1mp0rted0001");
    const imports = h.calls.filter(
        (c) => c.path === "/v1/environments/imports",
    );
    expect(imports).toHaveLength(1);
    const body = JSON.parse(String(imports[0].options.body));
    expect(body).toMatchObject({
        name: "order-status",
        evidence_kind: "synthetic",
        policy: { tenant: "synthetic", project: "inventory" },
    });
    expect(body.content.trim().split("\n")).toHaveLength(160);
    expect(requested(h, "/v1/managed-runs", "POST")).toBe(false);
});
