import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { chargeResults, openChargeRecovery } from "./budgets.ts";
import { budgetDetailViews } from "./detail-views.ts";
import { openMarkUnknown, openReconcileCharge } from "./forms.ts";
import type { ChargeRecord, RecoveryPreview } from "./types.ts";

afterEach(() => {
    resetShell();
    vi.unstubAllGlobals();
});

const id = "request-id";
const recovery = `/v1/inference/requests/${id}/recovery`;
const acknowledge = `/v1/inference/requests/${id}/acknowledge-unknown`;

const record = (over: Partial<ChargeRecord> = {}): ChargeRecord => ({
    id,
    endpoint: "model",
    status: "pending",
    started_at: "2026-12-10T01:00:00Z",
    budget: {
        name: "budget",
        held_usd: "0.1",
        recorded_charge_usd: null,
        estimated_usd: null,
        revision: 0,
    },
    ...over,
});

const preview = (over: Partial<RecoveryPreview> = {}): RecoveryPreview => ({
    request: record(),
    expected_digest: "a".repeat(64),
    runner_state: "inactive",
    can_acknowledge: true,
    checked_at: "2026-12-10T01:05:00Z",
    ...over,
});

const writes = (h: Harness) =>
    h.calls.filter((c) => c.options.method && c.options.method !== "GET");
const reads = (h: Harness, path: string) =>
    h.calls.filter((c) => c.path === path && !c.options.method).length;

type Gate = () => Response | Promise<Response>;

async function setup(routes: Record<string, Gate> = {}) {
    const h = connectHarness(createHarness());
    h.route = async (path, options) => {
        const route = routes[`${options.method ?? "GET"} ${path}`];
        if (route) return route();
        if (path === "/v1/inference/aliases")
            return h.response(200, {
                items: [],
                errors: [],
                next_cursor: null,
            });
        return h.normal(path);
    };
    const context = studioContext(h.studio);
    const screen = render(DetailHost, {
        props: { views: budgetDetailViews },
        context,
    });
    render(FormHost, { context });
    return { h, screen };
}

const detail = () => page.getByRole("dialog");

async function showPreview(
    h: Harness,
    gates: { next: ReturnType<typeof deferred<Response>> },
    value: RecoveryPreview,
    runId = "comparison",
) {
    gates.next = deferred<Response>();
    openChargeRecovery(h.studio, id, runId);
    await expect.poll(() => gates.next.requested).toBe(true);
    gates.next.resolve(h.response(200, value));
}

it("test_review_is_read_only_guards_active_runner_and_discards_stale_reads", async () => {
    const gates = { next: deferred<Response>() };
    const write = deferred<Response>();
    const { h } = await setup({
        [`GET ${recovery}`]: () => gates.next.wait(),
        [`POST ${acknowledge}`]: () => write.wait(),
    });

    openChargeRecovery(h.studio, id, "comparison");
    await expect.poll(() => gates.next.requested).toBe(true);
    const other = { key: "other", title: "Another view", label: "", view: "x" };
    h.studio.openDetail(other);
    gates.next.resolve(h.response(200, preview()));
    await Promise.resolve();
    expect(h.studio.detail?.key).toBe("other");
    await expect.element(page.getByText("Another view")).toBeVisible();

    const active = preview({ runner_state: "active", can_acknowledge: false });
    await showPreview(h, gates, active);
    await expect.element(detail().getByText(/still active/)).toBeVisible();
    expect(
        detail().getByRole("button", { name: "Mark outcome unknown" }).query(),
    ).toBeNull();
    expect(
        openMarkUnknown(h.studio, {
            id,
            runId: "comparison",
            epoch: h.studio.epoch,
            preview: active,
        }),
    ).toBe(false);
    expect(h.studio.form).toBeNull();

    await showPreview(
        h,
        gates,
        preview({ runner_state: "unavailable", can_acknowledge: false }),
    );
    await expect
        .element(detail().getByText(/could not be checked/))
        .toBeVisible();
    expect(
        detail().getByRole("button", { name: "Mark outcome unknown" }).query(),
    ).toBeNull();

    await showPreview(h, gates, preview({ runner_state: "untracked" }));
    await expect
        .element(detail().getByText(/missing lock is not proof/))
        .toBeVisible();
    await expect
        .element(detail().getByRole("button", { name: "Back to comparison" }))
        .toBeVisible();
    expect(writes(h)).toEqual([]);

    await detail()
        .getByRole("button", { name: "Mark outcome unknown" })
        .click();
    const form = page.getByRole("dialog", { name: "Mark outcome unknown" });
    const stopped = form.getByRole("checkbox", {
        name: /I checked that the original runner has stopped/,
    });
    await expect.element(stopped).not.toBeChecked();
    expect(
        h.studio.form?.fields.find((f) => f.name === "runner_stopped")
            ?.required,
    ).toBe(true);
    await expect
        .element(form.getByLabelText("How did you check?"))
        .toHaveAttribute("maxlength", "500");
    expect(writes(h)).toEqual([]);

    await form.getByLabelText("How did you check?").fill("incident 123");
    await stopped.click();
    await form
        .getByRole("button", { name: "Mark unknown · keep funds held" })
        .click();
    await expect.poll(() => write.requested).toBe(true);
    const sent = writes(h);
    expect(sent).toHaveLength(1);
    const body = JSON.parse(String(sent[0].options.body));
    expect(body.expected_digest).toBe("a".repeat(64));
    expect(body.runner_stopped).toBe(true);
    expect(body.evidence_ref).toBe("incident 123");

    write.resolve(
        h.response(
            200,
            record({
                status: "unknown",
                unknown_review: {
                    actor: "<img>",
                    at: "now",
                    evidence_ref: "<script>",
                },
            }),
        ),
    );
    await expect
        .element(page.getByRole("dialog", { name: "Outcome marked unknown" }))
        .toBeVisible();
    await expect.element(detail().getByText(/funds remain held/)).toBeVisible();
    await expect
        .element(detail().getByRole("button", { name: "Back to comparison" }))
        .toBeVisible();
    await expect
        .element(detail().getByRole("button", { name: "Reconcile charge" }))
        .toBeVisible();
    await expect
        .element(detail().getByText("<img>", { exact: true }))
        .toBeVisible();
    expect(document.body.querySelector("[role=dialog] img")).toBeNull();
    expect(document.body.querySelector("[role=dialog] script")).toBeNull();
    expect(writes(h)).toHaveLength(1);
    expect(reads(h, recovery)).toBe(4);
});

it("test_lost_acknowledgement_response_checks_saved_state_without_automatic_retry", async () => {
    const gates = { next: deferred<Response>() };
    const { h } = await setup({
        [`GET ${recovery}`]: () => gates.next.wait(),
        [`POST ${acknowledge}`]: () =>
            h.response(500, { detail: "<provider-secret>" }),
    });
    await showPreview(h, gates, preview());
    await detail()
        .getByRole("button", { name: "Mark outcome unknown" })
        .click();
    const form = page.getByRole("dialog", { name: "Mark outcome unknown" });
    const request = h.studio.form;
    await form.getByLabelText("How did you check?").fill("synthetic restart");
    await form.getByRole("checkbox").click();
    await form
        .getByRole("button", { name: "Mark unknown · keep funds held" })
        .click();

    await expect
        .element(page.getByRole("dialog", { name: "Check the saved request" }))
        .toBeVisible();
    expect(writes(h)).toHaveLength(1);
    await expect
        .element(detail().getByText(/may already be saved/))
        .toBeVisible();
    await expect.element(detail().getByText("<provider-secret>")).toBeVisible();
    expect(
        document.body.querySelector("[role=dialog] provider-secret"),
    ).toBeNull();
    await expect
        .element(detail().getByRole("button", { name: "Back to comparison" }))
        .toBeVisible();
    await expect(
        request?.onSubmit(
            {},
            document.createElement("form"),
        ) as Promise<unknown>,
    ).rejects.toThrow(/Check the saved request/);
    expect(writes(h)).toHaveLength(1);

    gates.next = deferred<Response>();
    await detail().getByRole("button", { name: "Check saved request" }).click();
    await expect.poll(() => gates.next.requested).toBe(true);
    expect(h.studio.detail?.params).toEqual({ id, runId: "comparison" });
    gates.next.resolve(
        h.response(
            200,
            preview({
                request: record({
                    status: "unknown",
                    unknown_review: {
                        actor: "operator",
                        at: "now",
                        evidence_ref: "restart",
                    },
                }),
                runner_state: "not_pending",
                can_acknowledge: false,
            }),
        ),
    );
    await expect
        .element(detail().getByText(/already has a recorded outcome/))
        .toBeVisible();
    expect(
        detail().getByRole("button", { name: "Mark outcome unknown" }).query(),
    ).toBeNull();
    await expect
        .element(detail().getByRole("button", { name: "Reconcile charge" }))
        .toBeVisible();
    expect(writes(h)).toHaveLength(1);

    gates.next = deferred<Response>();
    openChargeRecovery(h.studio, id);
    await expect.poll(() => gates.next.requested).toBe(true);
    h.studio.disconnect(false);
    gates.next.resolve(h.response(200, preview()));
    await Promise.resolve();
    expect(h.studio.detail).toBeNull();
    expect(writes(h)).toHaveLength(1);
});

it("test_disconnect_during_acknowledgement_never_restores_private_request_details", async () => {
    const gates = { next: deferred<Response>() };
    const write = deferred<Response>();
    const { h } = await setup({
        [`GET ${recovery}`]: () => gates.next.wait(),
        [`POST ${acknowledge}`]: () => write.wait(),
    });
    await showPreview(h, gates, preview(), "");
    await detail()
        .getByRole("button", { name: "Mark outcome unknown" })
        .click();
    const form = page.getByRole("dialog", { name: "Mark outcome unknown" });
    await form.getByLabelText("How did you check?").fill("synthetic restart");
    await form.getByRole("checkbox").click();
    await form
        .getByRole("button", { name: "Mark unknown · keep funds held" })
        .click();
    await expect.poll(() => write.requested).toBe(true);
    h.studio.disconnect(false);
    write.resolve(h.response(200, record({ status: "unknown" })));
    for (let i = 0; i < 20; i++) await Promise.resolve();
    expect(h.studio.detail).toBeNull();
    expect(h.studio.form).toBeNull();
    expect(chargeResults(h.studio).items).toEqual({});
    expect(writes(h)).toHaveLength(1);
});

it("test_charge_review_keeps_explicit_submit_and_return_to_comparison", async () => {
    const failed = record({
        id: "request",
        status: "failed",
        budget: {
            name: "approved",
            held_usd: ".1",
            recorded_charge_usd: null,
            estimated_usd: null,
            revision: 3,
        },
    });
    const { h } = await setup({
        "GET /v1/inference/requests/request": () => h.response(200, failed),
        "POST /v1/inference/requests/request/charge": () =>
            h.response(200, failed),
    });
    await openReconcileCharge(h.studio, "request", "run-a");
    expect(writes(h)).toEqual([]);
    const form = page.getByRole("dialog", { name: "Reconcile request charge" });
    await expect.element(form.getByText(/holds \$0\.10/)).toBeVisible();
    await form.getByLabelText("Confirmed charge (USD)").fill("0.02");
    await form
        .getByLabelText("Reconciliation evidence reference")
        .fill("Reviewed synthetic invoice");
    await form.getByRole("checkbox").click();
    expect(writes(h)).toEqual([]);
    await form.getByRole("button", { name: "Record charge" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "Request request" }))
        .toBeVisible();
    expect(
        writes(h).map((c) => ({
            path: c.path,
            body: JSON.parse(String(c.options.body)),
        })),
    ).toEqual([
        {
            path: "/v1/inference/requests/request/charge",
            body: {
                charge_usd: "0.02",
                evidence_ref: "Reviewed synthetic invoice",
                expected_revision: 3,
            },
        },
    ]);
    expect(h.studio.detail?.params).toEqual({ id: "request", runId: "run-a" });

    await detail().getByRole("button", { name: "Reconcile charge" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "Reconcile request charge" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Cancel" }).click();
    expect(writes(h)).toHaveLength(1);

    h.studio.openDetail({
        key: "inference-charge-result:request",
        title: "Request request",
        label: "Charge recorded",
        view: "inference-charge-result",
        params: { id: "request", runId: "run-a" },
    });
    await detail().getByRole("button", { name: "Back to comparison" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "environment-report:run-a",
        params: { id: "run-a" },
    });
});
