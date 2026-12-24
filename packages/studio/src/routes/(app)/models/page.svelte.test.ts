import "../../layout.css";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import {
    modelSearchDelay,
    modelSessionDelay,
} from "#lib/features/models/inventory.ts";
import { trainedModel } from "#lib/features/models/testing/fixtures.ts";
import type { TrainedModel } from "#lib/features/models/types.ts";
import { plan, schemas } from "#lib/features/plans/testing/fixtures.ts";
import {
    runTimer,
    sagemakerCatalog,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import DetailHost from "#lib/shell/detail-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    companySession,
    connectHarness,
    createHarness,
    deferred,
    response,
    type Harness,
} from "#lib/test/studio-harness.ts";
import ModelsPage from "./+page.svelte";

beforeEach(() => {
    gotoCalls.length = 0;
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const inventoryPage = (
    items: unknown[],
    query = "",
    next_cursor: number | null = null,
) => ({ items, query, next_cursor, errors: [], checked_at: "2026-12-09" });

const queryOf = (url: string) =>
    new URL(url, "https://studio.test").searchParams.get("query") ?? "";

type Answer = Response | Promise<Response> | undefined;

interface Options {
    items?: TrainedModel[];
    route?: (url: string, options: RequestInit) => Answer;
    setup?: (h: Harness) => void;
    /** Also renders the detail view host. */
    details?: boolean;
}

async function show({ items = [], route, setup, details }: Options = {}) {
    const h = connectHarness(createHarness());
    h.studio.page = "models";
    h.studio.schemas = schemas();
    h.route = async (url, options) => {
        const answer = route?.(url, options);
        if (answer) return answer;
        if (url.startsWith("/v1/trained-models?"))
            return h.response(200, inventoryPage(items, queryOf(url)));
        return h.normal(url);
    };
    setup?.(h);
    const context = studioContext(h.studio);
    render(ModelsPage, { context });
    render(FormHost, { context });
    if (details) render(DetailHost, { context });
    await expect
        .element(page.getByRole("heading", { name: "Trained models" }))
        .toBeVisible();
    return h;
}

const rowButtons = (name: RegExp) =>
    page.getByRole("button", { name }).elements().length;

it("distinguishes same-name checkpoints and their actions by creation time", async () => {
    const items = ["a", "b"].map((id, i) => ({
        ...trainedModel(id),
        name: "harbor-sft",
        created_at: `2026-12-13T0${i}:00:00Z`,
    }));
    const h = await show({ items });
    const names = page.getByRole("button", { name: /^harbor-sft/ });
    await expect.element(names).toHaveLength(2);
    const labels = names.elements().map((el) => el.textContent?.trim());
    expect(labels[0]).not.toBe(labels[1]);
    expect(labels.join(" ")).not.toContain("aaaaaa");
    await names.nth(1).click();
    expect(h.studio.detail?.key).toBe("trained-model:" + items[1].id);
});

it("shows the empty inventory with the search box and the way to training", async () => {
    await show();

    await expect
        .element(page.getByRole("heading", { name: "No trained models yet" }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Your weights and evaluation results will appear here after training.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("searchbox", { name: "Find a model" }))
        .toHaveAttribute("maxlength", "120");
    await expect
        .element(page.getByText(/^0 models shown · Checked /))
        .toBeVisible();
    const links = page.getByRole("link", { name: "View training" });
    expect(links.elements()).toHaveLength(1);
    await expect.element(links).toHaveAttribute("href", "/studio/training");
    await expect
        .element(page.getByRole("link", { name: "Inference" }))
        .toHaveAttribute("href", "/studio/inference");
});

it("offers a new run when managed compute is available", async () => {
    const h = await show({
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog();
        },
    });

    await expect
        .element(page.getByRole("button", { name: "New run" }))
        .toBeEnabled();
    expect(
        page.getByRole("link", { name: "View training" }).elements(),
    ).toHaveLength(1);
    h.studio.managed.pending = {
        id: "x",
        body: "{}",
        path: "/v1/managed-runs",
        epoch: h.studio.epoch,
    };
    await expect
        .element(page.getByRole("button", { name: "New run" }))
        .toBeDisabled();
});

it("test_server_search_paginates_and_late_replies_cannot_replace_current_query", async () => {
    const initial = deferred<Response>();
    let next: ((url: string) => Answer) | null = null;
    const h = await show({
        route: (url) =>
            url.startsWith("/v1/trained-models?")
                ? (next?.(url) ?? initial.wait())
                : undefined,
    });
    await expect.poll(() => initial.requested).toBe(true);

    await page
        .getByRole("searchbox", { name: "Find a model" })
        .fill("older %_");
    initial.resolve(h.response(200, inventoryPage([trainedModel()])));
    await expect
        .element(page.getByText("Loading models…", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "owned-a" }))
        .not.toBeInTheDocument();

    next = (url) =>
        h.response(
            200,
            url.includes("before=80")
                ? inventoryPage([trainedModel("c")], "older %_")
                : inventoryPage([trainedModel("b")], "older %_", 80),
        );
    await runTimer(h.timers, modelSearchDelay);
    await expect
        .element(page.getByRole("button", { name: "owned-b", exact: true }))
        .toBeVisible();
    expect(h.calls.at(-1)?.path).toBe(
        "/v1/trained-models?limit=50&query=older%20%25_",
    );

    await page.getByRole("button", { name: "Load more" }).click();
    await expect
        .element(page.getByRole("button", { name: "owned-c", exact: true }))
        .toBeVisible();
    expect(h.calls.at(-1)?.path).toBe(
        "/v1/trained-models?limit=50&query=older%20%25_&before=80",
    );
    await expect
        .element(page.getByRole("button", { name: "Load more" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText(/^2 models shown · Checked /))
        .toBeVisible();

    const late = deferred<Response>();
    next = () => late.wait();
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect.poll(() => late.requested).toBe(true);
    h.studio.disconnect(false);
    late.resolve(
        h.response(200, inventoryPage([trainedModel("d")], "older %_")),
    );
    await expect
        .element(page.getByRole("button", { name: "owned-d" }))
        .not.toBeInTheDocument();
    expect(h.studio.modelInventory.items).toEqual([]);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("says when no model matches the search", async () => {
    const h = await show({ items: [trainedModel()] });
    await expect
        .element(page.getByRole("button", { name: "owned-a", exact: true }))
        .toBeVisible();
    h.route = async (url) =>
        url.startsWith("/v1/trained-models?")
            ? h.response(200, inventoryPage([], queryOf(url)))
            : h.normal(url);

    await page.getByRole("searchbox", { name: "Find a model" }).fill("none");
    await runTimer(h.timers, modelSearchDelay);

    await expect
        .element(page.getByRole("heading", { name: "No matching models" }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Try a different name, dataset, run ID or weight hash.",
            ),
        )
        .toBeVisible();
});

it("test_failed_reads_keep_snapshot_and_never_claim_an_empty_or_complete_inventory", async () => {
    let answer = () => response(200, inventoryPage([trainedModel()]));
    const h = await show({
        route: (url) =>
            url.startsWith("/v1/trained-models?") ? answer() : undefined,
    });
    const row = page.getByRole("button", { name: "owned-a", exact: true });
    await expect.element(row).toBeVisible();

    answer = () => response(500, { detail: "private server path" });
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect
        .element(
            page.getByText(
                "Refresh failed. Showing the last saved list; open a model to check its current status.",
            ),
        )
        .toBeVisible();
    await expect.element(row).toBeVisible();
    expect(document.body.textContent).not.toContain("private server path");

    answer = () => response(200, { items: [] });
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect.poll(() => h.studio.modelInventory.loading).toBe(false);
    await expect.element(row).toBeVisible();

    answer = () =>
        response(200, {
            ...inventoryPage([], "", 10),
            errors: [{ id: "corrupt" }],
        });
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect
        .element(page.getByText("Models could not be loaded completely."))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "1 model records could not be verified on this page. An operator needs to check storage.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Load more" }))
        .toBeVisible();
    await expect
        .element(page.getByText("No trained models yet"))
        .not.toBeInTheDocument();
});

it("reports a first load that failed without claiming an empty inventory", async () => {
    await show({
        route: (url, options) =>
            url.startsWith("/v1/trained-models?")
                ? new Response("{}", { status: 500 })
                : options && undefined,
    });

    await expect
        .element(
            page.getByText("Models could not be loaded. Refresh to try again."),
        )
        .toBeVisible();
    await expect
        .element(page.getByText("No trained models yet"))
        .not.toBeInTheDocument();
});

it("test_model_details_escape_content_and_inference_rechecks_availability_without_sending", async () => {
    const m = {
        ...trainedModel(),
        name: "<img src=x onerror=alert(1)>",
        base_model: '"<script>',
    };
    const listed = {
        ...m,
        serving: { ...m.serving, available: true, state: "serving" },
    };
    let detail: TrainedModel = m;
    const h = await show({
        items: [listed],
        route: (url) =>
            url === `/v1/trained-models/${m.id}`
                ? new Response(JSON.stringify(detail), { status: 200 })
                : undefined,
    });

    const name = page.getByRole("button", {
        name: "<img src=x onerror=alert(1)>",
        exact: true,
    });
    await expect.element(name).toBeVisible();
    await expect
        .element(page.getByText('"<script> · Synthetic data', { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Ready", { exact: true }))
        .toBeVisible();
    expect(document.querySelector("table img, table script")).toBeNull();

    await page.getByRole("button", { name: `Try model ${m.name}` }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("This model is not available for inference. Refresh its status.");
    expect(gotoCalls).toEqual([]);

    detail = listed;
    await page.getByRole("button", { name: `Try model ${m.name}` }).click();
    await expect.poll(() => gotoCalls).toEqual(["/studio/inference"]);
    expect(h.studio.inference.model).toBe(m.serving.model);
    expect(h.studio.inference.stream).toBe(false);
    expect(writesOf(h.calls)).toHaveLength(0);

    await name.click();
    expect(h.studio.detail).toMatchObject({
        key: `trained-model:${m.id}`,
        title: m.name,
        label: '"<script>',
        view: "trained-model",
    });
});

it("lists an unavailable model as not serving with a View model action", async () => {
    const h = await show({ items: [trainedModel()] });

    await expect
        .element(page.getByText("Not serving", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("4 / 4 passed", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("SFT · LoRA", { exact: true }))
        .toBeVisible();
    await page.getByRole("button", { name: "View model owned-a" }).click();
    expect(h.studio.detail?.key).toBe(`trained-model:${"a".repeat(32)}`);
});

function sessionModels() {
    const a = { ...trainedModel("a"), original_startup_ms: 263991 };
    const b = { ...trainedModel("b"), serving_session: "d".repeat(32) };
    b.serving.session_phase = "candidate";
    const c = { ...trainedModel("c"), serving_session: "e".repeat(32) };
    Object.assign(c.serving, {
        available: true,
        state: "serving",
        requests_remaining: 21,
        expires_at: Math.floor(Date.now() / 1000) + 3600,
    });
    return [a, b, c];
}

it("test_models_prioritize_existing_sessions_and_require_review_for_a_cold_start", async () => {
    const h = await show({
        items: sessionModels(),
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog();
        },
    });

    const firstCell = (row: number) =>
        page
            .getByRole("row")
            .filter({ has: page.getByRole("cell") })
            .nth(row - 1)
            .getByRole("cell")
            .first();
    await expect.element(firstCell(1)).toHaveTextContent("owned-c");
    await expect.element(firstCell(2)).toHaveTextContent("owned-b");
    await expect.element(firstCell(3)).toHaveTextContent("owned-a");
    await expect.element(page.getByText(/^21 left · ends /)).toBeVisible();
    await expect
        .element(page.getByText("Starting GPU", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("First startup · 264s", { exact: true }))
        .toBeVisible();
    expect(rowButtons(/^Start inference/)).toBe(1);
    expect(rowButtons(/^Try model/)).toBe(1);
    expect(rowButtons(/^View session/)).toBe(1);
    expect(writesOf(h.calls)).toHaveLength(0);

    const items = h.studio.modelInventory.items;
    items[2].serving.expires_at = 1;
    await expect
        .element(page.getByRole("button", { name: /^Try model/ }))
        .not.toBeInTheDocument();
    items[0].access = { allowed: false };
    await expect
        .element(page.getByRole("button", { name: /^Start inference/ }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText("Access blocked", { exact: true }))
        .toBeVisible();
});

it("opens the session or the saved serving form from a row", async () => {
    const h = await show({
        items: sessionModels(),
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog();
        },
    });

    await page.getByRole("button", { name: "View session owned-b" }).click();
    expect(h.studio.detail).toMatchObject({
        key: `managed-run:${"d".repeat(32)}`,
        view: "managed-run",
    });
    h.studio.closeDetail();

    await page.getByRole("button", { name: "Start inference owned-a" }).click();
    await expect.poll(() => h.studio.form).not.toBeNull();
    await expect
        .poll(() =>
            h.calls.some((c) =>
                c.path.startsWith(`/v1/managed-runs/${"a".repeat(32)}/serve?`),
            ),
        )
        .toBe(true);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("updates a starting session in place and keeps focus on its row", async () => {
    const m = trainedModel("a");
    m.serving.session_id = "c".repeat(32);
    m.serving.session_phase = "candidate";
    const other = trainedModel("b");
    const h = await show({
        items: [other, m],
        route: (url) =>
            url === `/v1/trained-models/${m.id}`
                ? new Response(
                      JSON.stringify({
                          ...m,
                          serving: {
                              ...m.serving,
                              session_phase: "serving",
                              available: true,
                              requests_remaining: 3,
                          },
                      }),
                      { status: 200 },
                  )
                : undefined,
    });

    const session = page.getByRole("button", { name: "View session owned-a" });
    await expect.element(session).toBeVisible();
    (session.element() as HTMLElement).focus();
    await expect
        .poll(() =>
            [...h.timers.values()].some((t) => t.delay === modelSessionDelay),
        )
        .toBe(true);
    await runTimer(h.timers, modelSessionDelay);

    const ready = page.getByRole("button", { name: "Try model owned-a" });
    await expect.element(ready).toBeVisible();
    await expect.element(ready).toHaveFocus();
    await expect.element(page.getByText(/^3 left/)).toBeVisible();
    expect(h.studio.modelInventory.next_cursor).toBeNull();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("says when session updates are interrupted", async () => {
    const m = trainedModel("a");
    m.serving.session_id = "c".repeat(32);
    const h = await show({
        items: [m],
        route: (url) =>
            url === `/v1/trained-models/${m.id}`
                ? new Response("{}", { status: 500 })
                : undefined,
    });
    await expect
        .poll(() =>
            [...h.timers.values()].some((t) => t.delay === modelSessionDelay),
        )
        .toBe(true);

    await runTimer(h.timers, modelSessionDelay);

    await expect
        .element(page.getByText("Session updates interrupted. Retrying…"))
        .toBeVisible();
});

it("lists serving plans under Advanced serving plans and opens the plan form", async () => {
    const h = await show({
        setup: (h) => {
            h.studio.plans = [
                plan(),
                plan({
                    id: "5e7e000001cd",
                    spec: { kind: "model", name: "chat" },
                }),
            ];
        },
    });

    await page.getByRole("button", { name: "Advanced serving plans" }).click();
    await expect
        .element(page.getByRole("button", { name: "Open chat" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Open support-tune" }))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "Open chat" }).click();
    expect(h.studio.detail).toMatchObject({ key: "plan:5e7e000001cd" });
    h.studio.closeDetail();

    await page.getByRole("button", { name: "New serving plan" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "New serving plan" }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

function batchModel(id = "a") {
    const m = trainedModel(id);
    const session = "f".repeat(31) + id;
    Object.assign(m.serving, {
        available: true,
        state: "serving",
        session_id: session,
        model: `managed-${session}`,
        max_batch_size: 4,
        in_flight: 0,
        requests_remaining: 8,
        max_output_tokens: 96,
        request_hold_usd: "0.010000",
    });
    return m;
}

interface BatchBody {
    model: string;
    max_tokens: number;
    items: { prompt: string; id: string }[];
}

const batchBodies = (h: Harness): BatchBody[] =>
    h.calls
        .filter((c) => c.path === "/v1/inference/batches")
        .map((c) => JSON.parse(String(c.options.body)) as BatchBody);

it("test_batch_form_limits_and_receipts_are_bound_to_one_session", async () => {
    const m = batchModel();
    const busy = batchModel("b");
    busy.serving.in_flight = 1;
    const h = await show({
        items: [m, busy],
        details: true,
        route: (url, options) => {
            if (url === `/v1/trained-models/${m.id}`) return response(200, m);
            if (url !== "/v1/inference/batches") return undefined;
            const body = JSON.parse(String(options.body)) as BatchBody;
            return response(200, {
                model: body.model,
                items: body.items.map((item, index) => ({
                    id: item.id,
                    model: body.model,
                    choices: [
                        {
                            message: { content: index ? "<private>" : "first" },
                            finish_reason: index ? "length" : "stop",
                        },
                    ],
                })),
            });
        },
    });

    await expect
        .element(page.getByRole("button", { name: "Run batch owned-a" }))
        .toBeVisible();
    expect(rowButtons(/^Run batch/)).toBe(1);
    expect(rowButtons(/^Try model/)).toBe(2);

    await page.getByRole("button", { name: "Run batch owned-a" }).click();
    const dialog = page.getByRole("dialog", { name: "Run batch" });
    await expect
        .element(dialog.getByText("owned-a · Reuse running GPU"))
        .toBeVisible();
    await expect
        .element(
            dialog.getByText(
                "2 to 4 prompts, one per line. Each reply has its own receipt.",
            ),
        )
        .toBeVisible();
    const submit = dialog.getByRole("button", { name: /^Run (batch|\d)/ });
    await expect.element(submit).toHaveTextContent("Run batch");
    await expect.element(submit).toBeDisabled();
    const prompts = dialog.getByRole("textbox", { name: "Prompts" });
    await expect.element(prompts).toHaveAttribute("maxlength", "128000");
    await prompts.fill("one");
    await expect.element(submit).toBeDisabled();
    await prompts.fill("a\nb\nc\nd\ne");
    await expect.element(submit).toBeDisabled();
    await prompts.fill("one\n\n two \n");
    await expect
        .element(submit)
        .toHaveTextContent("Run 2 prompts · $0.02 hold");
    await expect.element(submit).toBeEnabled();
    const listReads = () =>
        h.calls.filter((c) => c.path.startsWith("/v1/trained-models?")).length;
    const before = listReads();

    await submit.click();
    const results = page.getByRole("dialog", { name: "Batch results" });
    await expect.element(results).toBeVisible();
    await expect
        .element(results.getByText("owned-a · 2 replies"))
        .toBeVisible();
    await expect
        .element(results.getByText("Reply 1", { exact: true }))
        .toBeVisible();
    await expect
        .element(results.getByText("Reply 2 · Output limit reached"))
        .toBeVisible();
    await expect
        .element(results.getByText("<private>", { exact: true }))
        .toBeVisible();
    expect(document.querySelector("private")).toBeNull();
    const bodies = batchBodies(h);
    expect(bodies).toHaveLength(1);
    expect(bodies[0]).toMatchObject({
        model: m.serving.model,
        max_tokens: 96,
        items: [{ prompt: "one" }, { prompt: " two " }],
    });
    const [first, second] = bodies[0].items;
    expect(first.id).not.toBe(second.id);
    await expect
        .element(results.getByText(second.id, { exact: true }))
        .not.toBeInTheDocument();
    await results
        .getByRole("button", { name: "Show full receipt" })
        .nth(1)
        .click();
    await expect
        .element(results.getByText(second.id, { exact: true }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(1);
    expect(h.studio.form).toBeNull();
    await expect.poll(listReads).toBeGreaterThan(before);
});

it("shows the receipt ids once when a batch cannot be confirmed, and sends nothing for a changed session", async () => {
    const m = batchModel();
    let current: TrainedModel = m;
    const h = await show({
        items: [m],
        details: true,
        route: (url) => {
            if (url === `/v1/trained-models/${m.id}`)
                return response(200, current);
            if (url === "/v1/inference/batches")
                return response(503, { detail: "Workspace is restarting." });
            return undefined;
        },
    });

    await page.getByRole("button", { name: "Run batch owned-a" }).click();
    const dialog = page.getByRole("dialog", { name: "Run batch" });
    const submit = dialog.getByRole("button", { name: /^Run (batch|\d)/ });
    await dialog.getByRole("textbox", { name: "Prompts" }).fill("one\ntwo");
    current = {
        ...m,
        serving: { ...m.serving, in_flight: 1, max_batch_size: 0 },
    };
    await submit.click();
    await expect
        .element(dialog.getByText("Session changed or busy. No prompts sent."))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);

    current = m;
    await submit.click();
    const receipts = page.getByRole("dialog", {
        name: "Check batch receipts",
    });
    await expect
        .element(
            receipts.getByText(
                "Results could not be confirmed. Check Inference before submitting again.",
            ),
        )
        .toBeVisible();
    const bodies = batchBodies(h);
    expect(bodies).toHaveLength(1);
    await receipts.getByText("Receipts to check (2)").click();
    for (const item of bodies[0].items)
        await expect
            .element(receipts.getByText(item.id, { exact: true }))
            .toBeVisible();
    expect(document.body.textContent).not.toContain("Workspace is restarting.");
    expect(h.studio.form).toBeNull();
    expect(writesOf(h.calls)).toHaveLength(1);
});

for (const [failSecond, mixed] of [
    [false, false],
    [false, true],
    [true, false],
    [true, true],
]) {
    it(`packs ten prompts into one warm session and ${failSecond ? "stops on an uncertain batch" : "keeps reply order"} (mixed lengths ${mixed})`, async () => {
        const m = batchModel();
        m.serving.budget_requests_remaining = 10;
        m.serving.requests_remaining = 15;
        let posts = 0;
        const h = await show({
            items: [m],
            details: true,
            route: (url, options) => {
                if (url === `/v1/trained-models/${m.id}`)
                    return response(200, m);
                if (url !== "/v1/inference/batches") return undefined;
                posts++;
                if (failSecond && posts === 2)
                    return response(503, { detail: "Interrupted" });
                const body = JSON.parse(String(options.body)) as BatchBody;
                return response(200, {
                    model: body.model,
                    items: body.items.map((item) => ({
                        id: item.id,
                        model: body.model,
                        choices: [
                            {
                                message: {
                                    content: "Result " + item.prompt,
                                },
                                finish_reason: "stop",
                            },
                        ],
                    })),
                });
            },
        });
        await page.getByRole("button", { name: "Run batch owned-a" }).click();
        const dialog = page.getByRole("dialog", { name: "Run batch" });
        const submit = dialog.getByRole("button", {
            name: /^Run (batch|\d)/,
        });
        const input = dialog.getByRole("textbox", { name: "Prompts" });
        const lines = Array.from({ length: 10 }, (_, i) => "row-" + (i + 1));
        if (mixed) {
            for (const i of [0, 4]) lines[i] += "x".repeat(200);
            for (const i of [2, 6, 7, 8]) lines[i] += "y".repeat(50);
        }
        await input.fill([...lines, "over budget"].join("\n"));
        await expect.element(submit).toBeDisabled();
        await input.fill(lines.join("\n"));
        await expect
            .element(submit)
            .toHaveTextContent("Run 10 prompts · 3 batches · $0.1 hold");
        await submit.click();
        const detail = page.getByRole("dialog", {
            name: failSecond ? "Check batch receipts" : "Batch results",
        });
        await expect.element(detail).toBeVisible();
        const bodies = batchBodies(h);
        expect(bodies.map((b) => b.items.length)).toEqual(
            failSecond ? [4, 4] : [4, 4, 2],
        );
        expect(
            bodies.every(
                (b) => b.model === m.serving.model && b.max_tokens === 96,
            ),
        ).toBe(true);
        const rows = bodies.flatMap((b) => b.items);
        const indices = mixed
            ? [1, 3, 5, 9, 2, 6, 7, 8, 0, 4]
            : lines.map((_, i) => i);
        expect(rows.map((v) => v.prompt)).toEqual(
            indices.slice(0, failSecond ? 8 : 10).map((i) => lines[i]),
        );
        const confirmed = failSecond
            ? indices.slice(0, 4).sort((a, b) => a - b)
            : lines.map((_, i) => i);
        await expect
            .element(detail.getByText("Result row-4", { exact: true }))
            .toBeVisible();
        const sections = Array.from(
            detail.element().querySelectorAll("section:has(pre)"),
        );
        expect(
            sections.map((el) => el.querySelector("pre")?.textContent),
        ).toEqual(confirmed.map((i) => "Result " + lines[i]));
        expect(
            sections.map((el) => el.querySelector("h3")?.textContent),
        ).toEqual(confirmed.map((i) => "Reply " + (i + 1)));
        expect(new Set(rows.map((v) => v.id)).size).toBe(rows.length);
        if (failSecond) {
            await detail.getByText("Receipts to check (4)").click();
            if (mixed) {
                await expect
                    .element(detail.getByText("Unsent prompts · 1, 5"))
                    .toBeVisible();
                await expect
                    .element(detail.getByText("Prompt 3 ·", { exact: false }))
                    .toBeVisible();
            }
            await expect
                .element(
                    detail.getByText("4 confirmed · 4 to check · 2 unsent"),
                )
                .toBeVisible();
            for (const item of bodies[1].items)
                await expect
                    .element(detail.getByText(item.id, { exact: true }))
                    .toBeVisible();
        } else {
            await expect
                .element(detail.getByText("Reply 10", { exact: true }))
                .toBeVisible();
            await expect
                .element(detail.getByText("Result row-10", { exact: true }))
                .toBeVisible();
        }
    });
}

it("combines checkpoint filters with search and resets without starting a session", async () => {
    const filters = {
        base_model: "tiny",
        kind: "causal-lm",
        evaluation: "passed",
        method: "sft",
    };
    const h = await show({
        items: [trainedModel()],
        route: (url) => {
            if (!url.includes("evaluation=passed")) return;
            return new Response(
                JSON.stringify({ ...inventoryPage([], queryOf(url)), filters }),
                { headers: { "Content-Type": "application/json" } },
            );
        },
    });
    await expect
        .element(page.getByRole("button", { name: "owned-a", exact: true }))
        .toBeVisible();
    await page.getByRole("button", { name: "Filters", exact: true }).click();
    await page.getByRole("combobox", { name: "Base model" }).fill("tiny");
    await page
        .getByRole("combobox", { name: "Model type" })
        .selectOptions("causal-lm");
    await page
        .getByRole("combobox", { name: "Training method" })
        .selectOptions("sft");
    await page
        .getByRole("combobox", { name: "Evaluation result" })
        .selectOptions("passed");
    await page
        .getByRole("searchbox", { name: "Find a model" })
        .fill("acme + q");
    await runTimer(h.timers, modelSearchDelay);
    await expect
        .element(page.getByRole("heading", { name: "No matching models" }))
        .toBeVisible();
    const q = new URL(h.calls.at(-1)!.path, "https://studio.test").searchParams;
    expect(Object.fromEntries(q)).toEqual({
        ...filters,
        query: "acme + q",
        limit: "50",
    });
    await page.getByRole("button", { name: "Filters (4)" }).click();
    await page
        .getByRole("button", { name: "Clear search and filters" })
        .click();
    await runTimer(h.timers, modelSearchDelay);
    await expect
        .element(page.getByRole("button", { name: "owned-a", exact: true }))
        .toBeVisible();
    expect(h.calls.at(-1)?.path).toBe("/v1/trained-models?limit=50&query=");
    expect(writesOf(h.calls)).toEqual([]);
});

it("retains the archive rate across pages and resets it for a new workspace", async () => {
    const saved = (id: string) => ({
        ...trainedModel(id),
        storage: { project: "project", archive_bytes: 2 ** 30 },
    });
    const more = deferred<Response>();
    const h = await show({
        route: (url) => {
            if (!url.startsWith("/v1/trained-models?")) return undefined;
            return url.includes("before=80")
                ? more.wait()
                : response(200, inventoryPage([saved("a")], "", 80));
        },
    });
    await page.getByText("Archive storage").click();
    const rate = page.getByLabelText("USD per GiB-month");
    await rate.fill("0.025");
    await expect.element(page.getByText("$0.025 per month")).toBeVisible();
    await page.getByRole("button", { name: "Load more" }).click();
    await expect.poll(() => more.requested).toBe(true);
    more.resolve(response(200, inventoryPage([saved("b")])));
    await expect.element(page.getByText("2 GiB · 2 of 2 shown")).toBeVisible();
    await expect.element(rate).toHaveValue("0.025");
    await expect.element(page.getByText("$0.05 per month")).toBeVisible();
    h.studio.epoch++;
    await expect.element(rate).toHaveValue("");
    expect(writesOf(h.calls)).toEqual([]);
});

it("keeps visible checkpoint columns in this workspace and only shows verified archive fields", async () => {
    await page.viewport(1280, 800);
    const saved = {
        ...trainedModel("a"),
        storage: { project: "release-checks", archive_bytes: 2 ** 30 },
        created_at: "2026-11-23T14:00:00Z",
    };
    const hidden = {
        ...trainedModel("b"),
        storage: { project: "withdrawn-project", archive_bytes: 2 ** 31 },
        access: { allowed: false },
    };
    const h = await show({ items: [saved, hidden] });
    await expect
        .element(page.getByRole("button", { name: "owned-a", exact: true }))
        .toBeVisible();
    const header = (name: string) =>
        page.getByRole("columnheader", { name, exact: true });
    const menu = page.getByRole("button", { name: "Choose model columns" });
    await expect.element(header("Method")).toBeVisible();
    await expect.element(header("Project")).not.toBeInTheDocument();
    const reads = h.calls.length;
    await menu.click();
    for (const name of [
        "Method",
        "Run ID",
        "Project",
        "Archive size",
        "Created",
        "Base model",
        "Training steps",
    ]) {
        await page.getByRole("menuitemcheckbox", { name, exact: true }).click();
    }
    await userEvent.keyboard("{Escape}");
    await expect.element(header("Project")).toBeVisible();
    await expect.element(header("Method")).not.toBeInTheDocument();
    const row = page.getByRole("row").filter({ hasText: "owned-a" });
    await expect.element(row).toHaveTextContent("release-checks");
    await expect.element(row).toHaveTextContent("1 GiB");
    await expect.element(row).toHaveTextContent(saved.id);
    await expect.element(row).toHaveTextContent("80");
    const denied = page.getByRole("row").filter({ hasText: "owned-b" });
    await expect.element(denied).not.toHaveTextContent("withdrawn-project");
    await expect.element(denied).not.toHaveTextContent("2 GiB");
    const prefs = h.storage;
    h.studio.modelInventory.error = "Refresh failed";
    await expect.element(row).not.toHaveTextContent("release-checks");
    await expect.element(row).not.toHaveTextContent("1 GiB");
    h.studio.modelInventory.error = "";
    await expect.element(row).toHaveTextContent("release-checks");
    expect(prefs.size).toBe(1);
    expect([...prefs.values()][0]).not.toMatch(/release-checks|owned|aaaaaaaa/);
    h.studio.workspaceId = "ws-0000000000000001";
    await expect.element(header("Project")).not.toBeInTheDocument();
    await expect.element(header("Method")).toBeVisible();
    h.studio.workspaceId = "home";
    await expect.element(header("Project")).toBeVisible();
    await menu.click();
    await page.getByRole("menuitem", { name: "Reset columns" }).click();
    await expect.element(header("Project")).not.toBeInTheDocument();
    await expect.element(header("Method")).toBeVisible();
    expect(h.calls).toHaveLength(reads);
});

const scopedModel = (id: string): TrainedModel => ({
    ...trainedModel(id),
    metadata: {
        owner: "mine",
        project: "inventory-review",
        lora_rank: 16,
        evidence_kind: "synthetic",
        starting_point: "base",
    },
});
const choice = (id: string) =>
    page.getByRole("checkbox", { name: `Select owned-${id} for comparison` });

it("compares the exact selected rows across pages within the signed-in member's project", async () => {
    const root = "/v1/trained-models";
    const a = scopedModel("a"),
        b = scopedModel("b");
    const filters = {
        owner: "mine",
        project: "inventory-review",
        lora_rank: 16,
    };
    const compare =
        root +
        "/" +
        a.id +
        "/compare/" +
        b.id +
        "?latest=false&include_compute=true&include_charges=true&include_settings=true";
    const h = await show({
        items: [a],
        details: true,
        setup({ studio }) {
            studio.token = "";
            studio.session = companySession();
        },
        route(url) {
            if (url === root + "/" + b.id) return response(200, b);
            if (url === compare)
                return response(503, { detail: "Temporary error" });
            if (!url.startsWith(root + "?") || !url.includes("owner=mine"))
                return;
            const q = new URL(url, "https://studio.test").searchParams;
            const second = q.get("before") === "9";
            return response(200, {
                ...inventoryPage(second ? [b] : [a], "", second ? null : 9),
                filters: q.has("kind")
                    ? { ...filters, kind: "causal-lm" }
                    : filters,
            });
        },
    });
    await expect
        .element(page.getByRole("button", { name: "owned-a", exact: true }))
        .toBeVisible();
    await page.getByRole("button", { name: "Filters", exact: true }).click();
    await page.getByRole("combobox", { name: "Owner" }).selectOptions("mine");
    await page
        .getByRole("combobox", { name: "Project" })
        .fill("inventory-review");
    await page.getByLabelText("LoRA rank").fill("16");
    await runTimer(h.timers, modelSearchDelay);
    await choice("a").click();
    await page.getByRole("button", { name: "Load more", exact: true }).click();
    await choice("b").click();
    await expect.element(choice("a")).toBeChecked();
    await page
        .getByRole("button", { name: "Compare models", exact: true })
        .click();
    await expect
        .element(page.getByRole("combobox", { name: "Baseline" }))
        .toHaveValue(a.id);
    await expect
        .element(page.getByRole("combobox", { name: "Candidate" }))
        .toHaveValue(b.id);
    await expect
        .element(page.getByText(/saved results couldn.t be verified/i))
        .toBeVisible();
    const paths = h.calls.map((c) => c.path);
    expect(paths).toContain(compare);
    const filtered = paths.filter(
        (path) => path.startsWith(root + "?") && path.includes("owner=mine"),
    );
    expect(filtered).toHaveLength(3);
    for (const path of filtered) {
        const params = new URL(path, "https://studio.test").searchParams;
        expect(Object.fromEntries(params)).toMatchObject({
            ...filters,
            lora_rank: "16",
        });
    }
    expect(filtered[2]).toContain("kind=causal-lm");
    expect(writesOf(h.calls)).toEqual([]);
});

it("clears the selection and results on a mismatched project response", async () => {
    const a = scopedModel("a"),
        b = scopedModel("b");
    let mismatch = false;
    const h = await show({
        items: [a, b],
        route(url) {
            if (!url.includes("project=inventory-review")) return;
            const items = mismatch
                ? [{ ...a, metadata: { ...a.metadata, project: "other" } }]
                : [a, b];
            return response(200, {
                ...inventoryPage(items),
                filters: { project: "inventory-review" },
            });
        },
    });
    await expect.element(choice("a")).toBeVisible();
    await choice("a").click();
    await page.getByRole("button", { name: "Filters", exact: true }).click();
    await page
        .getByRole("combobox", { name: "Project" })
        .fill("inventory-review");
    await runTimer(h.timers, modelSearchDelay);
    await expect.element(choice("a")).not.toBeChecked();
    await choice("b").click();
    await expect
        .element(page.getByRole("button", { name: "Clear selection" }))
        .toBeVisible();
    mismatch = true;
    await page.getByRole("button", { name: "Refresh models" }).click();
    await expect
        .element(
            page.getByText(
                "Models could not be loaded. Refresh to try again.",
                { exact: true },
            ),
        )
        .toBeVisible();
    expect(h.studio.modelInventory.items).toEqual([]);
    await expect
        .element(page.getByRole("button", { name: "Clear selection" }))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toEqual([]);
});

const modelAction = (name: string) =>
    page.getByRole("button", { name, exact: true });
const onVersion = (id: string, version = "e") => ({
    ...scopedModel(id),
    source: {
        kind: "datasets",
        name: "Sales",
        id: version.repeat(64),
        evidence_kind: "synthetic",
    },
});

it("selects other checkpoints on this dataset version without changing the baseline", async () => {
    await page.viewport(320, 780);
    const h = await show({
        items: [
            onVersion("b"),
            onVersion("c", "f"),
            onVersion("a"),
            onVersion("e"),
            { ...onVersion("f"), kind: "reward-model" },
            {
                ...onVersion("d"),
                metadata: undefined,
                access: { allowed: false },
            },
        ],
    });
    await choice("e").click();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        innerWidth,
    );
    await modelAction("Select 3 from this dataset").click();
    for (const id of ["b", "e", "a"])
        await expect.element(choice(id)).toBeChecked();
    await expect.element(choice("c")).not.toBeChecked();
    await expect.element(page.getByText(/Baseline · owned-e/)).toBeVisible();
    await expect.element(modelAction("Compare 3 models")).toBeEnabled();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        innerWidth,
    );
    await choice("e").click();
    await expect.element(modelAction("Compare models")).toBeVisible();
    await modelAction("Clear selection").click();
    await expect.element(choice("b")).not.toBeChecked();
    expect(writesOf(h.calls)).toEqual([]);
});

it("keeps a manual selection in click order across pages and excludes other results", async () => {
    const root = "/v1/trained-models";
    const a = onVersion("a"),
        b = onVersion("b"),
        c = onVersion("c"),
        d = onVersion("d");
    const h = await show({
        details: true,
        route(url) {
            if (url === root + "/" + c.id) return response(200, c);
            if (url.startsWith(root + "/") && url.includes("/comparisons?"))
                return response(503, {});
            if (!url.startsWith(root + "?")) return;
            const q = new URL(url, "https://studio.test").searchParams;
            return response(200, {
                ...inventoryPage(
                    q.has("before") ? [c] : [d, b, a],
                    "",
                    q.has("before") ? null : 4,
                ),
                filters: q.has("kind") ? { kind: "causal-lm" } : {},
            });
        },
    });
    await choice("b").click();
    await expect
        .element(modelAction("Select 3 from this dataset"))
        .not.toBeInTheDocument();
    await modelAction("Load more").click();
    await choice("c").click();
    await expect.element(choice("a")).toBeEnabled();
    await choice("a").click();
    await modelAction("Compare 3 models").click();
    await expect.element(modelAction("Retry comparison")).toBeVisible();
    const calls = h.calls.map((c) => c.path);
    expect(calls.filter((p) => p.includes("/compar"))).toEqual([
        root +
            "/" +
            b.id +
            "/comparisons?candidate=" +
            c.id +
            "&candidate=" +
            a.id +
            "&latest=false&include_compute=true&include_charges=true&include_settings=true",
    ]);
    expect(calls).toContain(root + "/" + c.id);
    expect(writesOf(h.calls)).toEqual([]);
});

it("limits selection to ten and frees a place on deselection", async () => {
    const h = await show({
        items: [..."abcdef12345"].map((id) => onVersion(id)),
    });
    for (const id of "abcdef1234") await choice(id).click();
    await expect.element(choice("5")).toBeDisabled();
    await expect.element(modelAction("Compare 10 models")).toBeEnabled();
    await choice("b").click();
    await expect.element(choice("5")).toBeEnabled();
    await choice("5").click();
    await expect.element(choice("b")).toBeDisabled();
    expect(writesOf(h.calls)).toEqual([]);
});

it("does not compare a subset if one of the selected checkpoints loses access", async () => {
    const a = onVersion("a"),
        b = onVersion("b"),
        c = onVersion("c"),
        d = onVersion("d");
    const h = await show({
        items: [a, b, c, d],
        details: true,
        route(url) {
            if (url.endsWith("/" + c.id)) return response(403, {});
            if (url.includes("?kind=causal-lm"))
                return response(200, {
                    ...inventoryPage([a, b, d]),
                    filters: { kind: "causal-lm" },
                });
        },
    });
    for (const id of "abc") await choice(id).click();
    await modelAction("Compare 3 models").click();
    await expect
        .element(page.getByText(/Couldn.t load saved models/))
        .toBeVisible();
    expect(h.calls.some((c) => c.path.includes("/compar"))).toBe(false);
    expect(h.studio.modelInventory.items.map((m) => m.id)).toEqual([d.id]);
    expect(writesOf(h.calls)).toEqual([]);
});

it("links a recovered grade separately from the original evaluation", async () => {
    const child = "d".repeat(32);
    const make = (id: string) => ({
        ...trainedModel(id),
        phase: "failed",
        evaluation: null,
        evaluation_run_id: child,
    });
    const h = await show({
        items: [
            make("a"),
            { ...make("b"), access: { allowed: false } },
            { ...make("c"), evaluation_run_id: "malformed" },
        ],
    });
    const links = page.getByRole("button", { name: /View recheck for/ });
    await expect.element(links).toBeVisible();
    await page
        .getByRole("button", { name: "View recheck for owned-a" })
        .click();
    expect(h.studio.detail?.params?.id).toBe(child);
    expect(writesOf(h.calls)).toHaveLength(0);
});
