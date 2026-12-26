import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { providerCatalog } from "#lib/features/developer/testing/fixtures.ts";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openInferenceAlias, openInferenceAliases } from "../open.ts";
import type { InferenceAlias } from "../types.ts";
import {
    editInferenceAlias,
    pendingAliasChange,
    reviewInferenceAlias,
    saveInferenceAlias,
} from "./aliases.ts";
import { alias, endpoint } from "./testing/fixtures.ts";
import type { AliasDraft } from "./types.ts";

afterEach(() => {
    vi.restoreAllMocks();
    resetShell();
});

type Mode = "ok" | "lost" | "disconnect";

function show({
    record = alias(),
    pages = [[alias()]] as InferenceAlias[][],
    errors = [] as unknown[],
    history = [] as Record<string, unknown>[],
} = {}) {
    const h = connectHarness(createHarness());
    const target = record.target!;
    const state = { mode: "ok" as Mode, record };
    h.route = async (path, options) => {
        if (options.method === "POST") {
            if (state.mode === "lost") throw new TypeError("Failed to fetch");
            if (state.mode === "disconnect") h.studio.disconnect(false);
            const body = JSON.parse(String(options.body));
            state.record = {
                ...state.record,
                revision: state.record.revision + 1,
                digest: "d".repeat(64),
                ...(body.enabled === undefined
                    ? {}
                    : { enabled: body.enabled }),
            };
            return h.response(201, state.record);
        }
        if (path === "/v1/inference/endpoints")
            return h.response(200, [target]);
        if (path === `/v1/inference/endpoints/${target.config.name}`)
            return h.response(200, target);
        if (path === "/v1/inference/requests") return h.response(200, []);
        const list = path.match(/^\/v1\/inference\/aliases(?:\?after=(.*))?$/);
        if (list) {
            const index = list[1] ? Number(list[1]) : 0;
            return h.response(200, {
                items: pages[index] ?? [],
                errors,
                next_cursor:
                    index + 1 < pages.length ? String(index + 1) : null,
            });
        }
        if (path.startsWith(`/v1/inference/aliases/${record.name}/events`))
            return h.response(200, { items: history, next_cursor: null });
        if (path === `/v1/inference/aliases/${record.name}`)
            return h.response(200, state.record);
        if (path.startsWith("/v1/inference/aliases/"))
            return h.response(404, { detail: "Model name not found" });
        return h.normal(path);
    };
    const context = studioContext(h.studio);
    render(DetailHost, { context });
    render(FormHost, { context });
    return { h, state };
}

const writes = (h: Harness) =>
    h.calls.filter((call) => call.options.method === "POST");

it("explains an unfunded project before opening a target review", async () => {
    const record = alias();
    Object.assign(record.target!, {
        funded_requests: 0,
        funding_limit: "project",
        monthly_available_usd: "0.009999",
    });
    const { h } = show({ record });
    await editInferenceAlias(h.studio, record);
    const form = page.getByRole("dialog", { name: "Switch orders" });
    await form.getByRole("textbox", { name: "Reason" }).fill("Check allowance");
    await form.getByRole("button", { name: "Review target" }).click();
    await expect.element(form.getByText(/Project budget has/)).toBeVisible();
    expect(pendingAliasChange(h.studio)).toBeNull();
    expect(writes(h)).toHaveLength(0);
});

it("test_selection_requires_review_and_apply_pins_both_target_and_previous_version", async () => {
    const { h } = show();
    const record = alias();
    const target = record.target!;
    await editInferenceAlias(h.studio, record);
    const form = page.getByRole("dialog", { name: "Switch orders" });
    await expect
        .element(form.getByRole("combobox", { name: "Target endpoint" }))
        .toHaveValue("v1");
    await form
        .getByRole("textbox", { name: "Reason" })
        .fill("Reviewed <release>");
    await form.getByRole("button", { name: "Review target" }).click();

    await expect
        .poll(() => h.studio.detail?.view)
        .toBe("inference-alias-review");
    await expect.poll(() => h.studio.form).toBeNull();
    expect(writes(h)).toHaveLength(0);
    const draft = pendingAliasChange(h.studio)!;
    expect(draft.body).toMatchObject({
        endpoint: "v1",
        expected_digest: record.digest,
        endpoint_digest: target.digest,
        budget_digest: target.budget!.digest,
        reason: "Reviewed <release>",
    });
    const review = page.getByRole("dialog", { name: "Switch orders" });
    await expect.element(review.getByText("Reviewed <release>")).toBeVisible();
    expect(document.querySelector("release")).toBeNull();
    await expect.element(review.getByText("Review routing")).toBeVisible();
    await expect
        .element(review.getByText("https://model.example/v1"))
        .toBeVisible();
    await review.getByRole("button", { name: "Apply change" }).click();

    await expect.poll(() => writes(h)).toHaveLength(1);
    expect(writes(h)[0].path).toBe("/v1/inference/aliases/orders/promote");
    await expect.poll(() => pendingAliasChange(h.studio)).toBeNull();
    expect((h.studio.inference.aliasRecord as InferenceAlias).revision).toBe(2);
    await expect
        .element(
            page
                .getByRole("dialog", { name: "orders" })
                .getByText("Model name · Version 2"),
        )
        .toBeVisible();
    expect(
        h.calls.some(
            (call) =>
                call.path.includes("completions") ||
                call.path.includes("/apply"),
        ),
    ).toBe(false);
});

it("test_lost_response_requires_reading_current_version_and_disconnect_drops_result", async () => {
    const { h, state } = show();
    const draft: AliasDraft = {
        name: "orders",
        action: "create",
        body: { name: "orders" },
        target: alias().target!,
        current: null,
    };
    reviewInferenceAlias(h.studio, draft);
    state.mode = "lost";
    await page
        .getByRole("dialog", { name: "Create orders" })
        .getByRole("button", { name: "Apply change" })
        .click();

    const check = page.getByRole("dialog", { name: "Check the model name" });
    await expect
        .element(check.getByRole("button", { name: "Check current version" }))
        .toBeVisible();
    await expect.element(check.getByText("Change not confirmed")).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Apply change" }))
        .not.toBeInTheDocument();
    expect(pendingAliasChange(h.studio)).toBeNull();
    await saveInferenceAlias(h.studio);
    expect(writes(h)).toHaveLength(1);

    state.mode = "disconnect";
    const epoch = h.studio.epoch;
    reviewInferenceAlias(h.studio, draft);
    await saveInferenceAlias(h.studio);
    expect(writes(h)).toHaveLength(2);
    expect(h.studio.inference.aliasRecord).toBeNull();
    expect(h.studio.epoch).toBe(epoch + 1);
    expect(h.studio.detail).toBeNull();
});

it("lists model names a page at a time and opens one", async () => {
    const { h } = show({
        pages: [
            [alias()],
            [
                alias({
                    name: "returns",
                    enabled: false,
                    endpoint: "v2",
                    revision: 4,
                }),
            ],
        ],
        errors: [{ name: "broken" }],
    });
    openInferenceAliases(h.studio);
    const list = page.getByRole("dialog", { name: "Model names" });
    await expect.element(list.getByText("v1 · Version 1")).toBeVisible();
    await expect.element(list.getByText("Active")).toBeVisible();
    await expect
        .element(
            list.getByText(
                "Some names could not be verified. Refresh before using them.",
            ),
        )
        .toBeVisible();
    await list.getByRole("button", { name: "Load more" }).click();
    await expect.element(list.getByText("v2 · Version 4")).toBeVisible();
    await expect.element(list.getByText("Paused")).toBeVisible();
    await expect
        .element(list.getByRole("button", { name: "Load more" }))
        .not.toBeInTheDocument();
    expect(h.studio.inferenceAliases.items.map((a) => a.name)).toEqual([
        "orders",
        "returns",
    ]);

    await list.getByRole("button", { name: "Open orders" }).click();
    const detail = page.getByRole("dialog", { name: "orders" });
    await expect
        .element(detail.getByText("Model name · Version 1"))
        .toBeVisible();
    await expect
        .element(detail.getByRole("button", { name: "Use model" }))
        .toBeEnabled();
});

it("explains when there are no model names yet", async () => {
    const { h } = show({ pages: [[]] });
    openInferenceAliases(h.studio);
    const list = page.getByRole("dialog", { name: "Model names" });
    await expect
        .element(list.getByRole("heading", { name: "No model names yet" }))
        .toBeVisible();
    await expect
        .element(list.getByText("Start with a registered endpoint."))
        .toBeVisible();
});

it("finds a name beyond the listed pages", async () => {
    const { h } = show({ pages: [[]] });
    openInferenceAliases(h.studio);
    await page
        .getByRole("dialog", { name: "Model names" })
        .getByRole("button", { name: "Find by name" })
        .click();
    const form = page.getByRole("dialog", { name: "Find model name" });
    await form.getByRole("textbox", { name: "Model name" }).fill("missing");
    await form.getByRole("button", { name: "Open" }).click();
    await expect.element(form.getByText("Model name not found")).toBeVisible();
    await form.getByRole("textbox", { name: "Model name" }).fill("orders");
    await form.getByRole("button", { name: "Open" }).click();
    await expect
        .element(
            page
                .getByRole("dialog", { name: "orders" })
                .getByText("Model name · Version 1"),
        )
        .toBeVisible();
});

it("uses a model name in the playground after reading it again", async () => {
    const { h } = show();
    openInferenceAlias(h.studio, "orders");
    const detail = page.getByRole("dialog", { name: "orders" });
    await detail.getByRole("button", { name: "Use model" }).click();
    await expect.poll(() => gotoCalls).toEqual(["/studio/inference"]);
    expect(h.studio.inference.model).toBe("orders");
    expect(h.studio.inference.view).toBe("playground");
    expect(h.studio.detail).toBeNull();
    expect(writes(h)).toHaveLength(0);
});

it("keeps an unavailable name open with its reason", async () => {
    const { h } = show({ record: alias({ blocker: "Endpoint lease ended" }) });
    openInferenceAlias(h.studio, "orders");
    const detail = page.getByRole("dialog", { name: "orders" });
    await expect
        .element(detail.getByText("Endpoint lease ended"))
        .toBeVisible();
    await expect.element(detail.getByText("Unavailable")).toBeVisible();
    await expect
        .element(detail.getByRole("button", { name: "Use model" }))
        .toBeDisabled();
});

it("pauses a name after asking for a reason", async () => {
    const { h } = show();
    openInferenceAlias(h.studio, "orders");
    await page
        .getByRole("dialog", { name: "orders" })
        .getByRole("button", { name: "Pause name" })
        .click();
    const form = page.getByRole("dialog", { name: "Pause orders" });
    await expect
        .element(
            form.getByText(
                "Existing requests may still finish. Other model names are unchanged.",
            ),
        )
        .toBeVisible();
    await form.getByRole("textbox", { name: "Reason" }).fill("Incident review");
    await form.getByRole("button", { name: "Pause name" }).click();
    await expect.poll(() => writes(h)).toHaveLength(1);
    expect(writes(h)[0].path).toBe("/v1/inference/aliases/orders/state");
    expect(JSON.parse(String(writes(h)[0].options.body))).toEqual({
        expected_digest: "c".repeat(64),
        enabled: false,
        reason: "Incident review",
    });
    const detail = page.getByRole("dialog", { name: "orders" });
    await expect.element(detail.getByText("Paused")).toBeVisible();
    await expect
        .element(detail.getByRole("button", { name: "Resume name" }))
        .toBeVisible();
});

it("says to reopen the name when pausing is not confirmed", async () => {
    const { h, state } = show();
    openInferenceAlias(h.studio, "orders");
    await page
        .getByRole("dialog", { name: "orders" })
        .getByRole("button", { name: "Pause name" })
        .click();
    state.mode = "lost";
    const form = page.getByRole("dialog", { name: "Pause orders" });
    await form.getByRole("textbox", { name: "Reason" }).fill("Incident review");
    await form.getByRole("button", { name: "Pause name" }).click();
    await expect
        .element(form.getByText(/Reopen the model name before retrying\.$/))
        .toBeVisible();
    expect(writes(h)).toHaveLength(1);
});

it("restores an older target from the history after review", async () => {
    const current = alias({ revision: 2, endpoint: "v1" });
    const target = current.target!;
    const { h } = show({
        record: current,
        history: [
            {
                revision: 2,
                endpoint: "v1",
                action: "promoted",
                at: "2026-12-02T10:00:00+00:00",
                reason: "Second",
            },
            {
                revision: 1,
                endpoint: "v1",
                action: "created",
                at: "2026-12-01T10:00:00+00:00",
                reason: "First",
                endpoint_digest: target.digest,
                budget_digest: target.budget!.digest,
            },
        ],
    });
    openInferenceAlias(h.studio, "orders");
    await page
        .getByRole("dialog", { name: "orders" })
        .getByRole("button", { name: "History & rollback" })
        .click();
    const history = page.getByRole("dialog", { name: "orders history" });
    await expect.element(history.getByText("Version 2 · v1")).toBeVisible();
    await expect.element(history.getByText("Current")).toBeVisible();
    await history
        .getByRole("button", { name: "Restore target from version 1" })
        .click();

    const form = page.getByRole("dialog", { name: "Restore orders" });
    await expect
        .element(form.getByText("Use the target from version 1."))
        .toBeVisible();
    await form.getByRole("textbox", { name: "Reason" }).fill("Roll back");
    await form.getByRole("button", { name: "Review target" }).click();
    await expect
        .poll(() => h.studio.detail?.view)
        .toBe("inference-alias-review");
    expect(pendingAliasChange(h.studio)).toMatchObject({
        action: "rollback",
        body: {
            expected_digest: current.digest,
            to_revision: 1,
            reason: "Roll back",
        },
    });
    expect(writes(h)).toHaveLength(0);
});

it("refuses to restore a target whose budget changed", async () => {
    const { h } = show({
        record: alias({ revision: 2 }),
        history: [
            {
                revision: 2,
                endpoint: "v1",
                action: "promoted",
                reason: "Second",
            },
            {
                revision: 1,
                endpoint: "v1",
                action: "created",
                reason: "First",
                endpoint_digest: "a".repeat(64),
                budget_digest: "e".repeat(64),
            },
        ],
    });
    openInferenceAlias(h.studio, "orders");
    await page
        .getByRole("dialog", { name: "orders" })
        .getByRole("button", { name: "History & rollback" })
        .click();
    await page
        .getByRole("button", { name: "Restore target from version 1" })
        .click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("The old target or budget changed. Open the current version.");
    expect(h.studio.form).toBeNull();
});

it("asks for an endpoint with a budget before creating a name", async () => {
    const { h } = show();
    h.route = async (path) => {
        if (path === "/v1/inference/endpoints")
            return h.response(200, [endpoint({ budget: null })]);
        if (path === "/v1/inference/aliases")
            return h.response(200, {
                items: [],
                errors: [],
                next_cursor: null,
            });
        if (path === "/v1/providers") return h.response(200, providerCatalog());
        if (path === "/v1/inference/budgets") return h.response(200, []);
        return h.normal(path);
    };
    await editInferenceAlias(h.studio);
    const detail = page.getByRole("dialog", {
        name: "Connect an endpoint first",
    });
    await expect
        .element(
            detail.getByText(
                "A model name points to an endpoint registered on this host with a shared budget.",
            ),
        )
        .toBeVisible();
    await detail.getByRole("button", { name: "Add endpoint" }).click();
    // The setup view replaces itself with this form once both reads finish.
    const setup = page.getByRole("dialog", {
        name: "Add an inference endpoint",
    });
    await expect
        .element(setup.getByRole("combobox", { name: "Provider" }))
        .toHaveValue("bedrock");
    expect(writes(h)).toHaveLength(0);
});
