import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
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
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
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
}

async function show({ items = [], route, setup }: Options = {}) {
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
    await expect
        .element(page.getByRole("heading", { name: "Trained models" }))
        .toBeVisible();
    return h;
}

const rowButtons = (name: RegExp) =>
    page.getByRole("button", { name }).elements().length;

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
    expect(links.elements()).toHaveLength(2);
    await expect
        .element(links.first())
        .toHaveAttribute("href", "/studio/training");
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
        .element(page.getByText("Search by name, base model or run ID."))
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
        page.getByRole("row").nth(row).getByRole("cell").first();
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
