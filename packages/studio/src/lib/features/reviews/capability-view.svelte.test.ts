import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";
import CapabilityView from "./capability-view.svelte";
import { capability, report, requested, sent } from "./testing/fixtures.ts";
import type { Capability } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const id = "cab0000001bb";
const path = `/v1/learning/capabilities/${id}`;
const searchDetail = {
    key: `capability:${id}`,
    title: "refund-rules v2",
    label: "Lesson set",
    view: "capability",
    params: { id },
};

interface Options {
    record?: Capability;
    route?: (
        url: string,
        options: RequestInit,
    ) => Response | Promise<Response> | undefined;
    setup?: (h: Harness) => void;
}

async function show({ record = capability(), route, setup }: Options = {}) {
    const h = connectHarness(createHarness());
    let current = record;
    h.route = async (url, options) => {
        const answer = route?.(url, options);
        if (answer) return answer;
        if (url === path) return h.response(200, current);
        if (url === `${path}/activate` || url === `${path}/deactivate`) {
            current = {
                ...current,
                status: url.endsWith("/activate") ? "active" : "retired",
            };
            return h.response(200, current);
        }
        if (url === "/v1/learning/capabilities")
            return h.response(200, [current]);
        if (url === "/v1/learning/reports")
            return h.response(200, h.studio.reports);
        if (url === `/v1/learning/events/${id}`)
            return h.response(200, [
                {
                    at: "2026-12-02T10:00:00+00:00",
                    action: "capability_built",
                    detail: {},
                },
            ]);
        return h.normal(url);
    };
    setup?.(h);
    h.studio.openDetail({ ...searchDetail });
    const context = studioContext(h.studio);
    render(CapabilityView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    render(FormHost, { context });
    await expect
        .element(page.getByRole("heading", { name: "Reviewed lessons" }))
        .toBeVisible();
    return h;
}

it("renames the detail once the version loads and lists its lessons as text", async () => {
    const h = await show({
        record: capability({
            content: {
                ...capability().content,
                lessons: [
                    {
                        key: "<b>refund-policy</b>",
                        lesson: "<img src=x onerror=alert(1)>",
                        scope: { site: "plant-a" },
                        source_ref: "ticket-42",
                        review: { reviewer: "Ada" },
                    },
                ],
            },
        }),
    });

    expect(h.studio.detail?.title).toBe("refund-rules");
    expect(h.studio.detail?.label).toBe("Lesson set · version 2");
    await expect
        .element(page.getByText("draft", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByRole("heading", {
                level: 4,
                name: "<b>refund-policy</b>",
            }),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByText("<img src=x onerror=alert(1)>", { exact: true }),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByText("Source: ticket-42 · Reviewed by Ada", {
                exact: true,
            }),
        )
        .toBeVisible();
    expect(document.querySelector("img, b")).toBeNull();
    await expect
        .element(
            page.getByText(
                "Activation requires a passing HTTP comparison on customer-labeled data. It updates scoped guidance, not model traffic.",
            ),
        )
        .toBeVisible();
});

it("downloads the bundle as <name>-v<version>.zip", async () => {
    const h = await show({
        route: (url) =>
            url === `${path}/export`
                ? new Response(new Blob(["zip"]), { status: 200 })
                : undefined,
    });

    await page.getByRole("button", { name: "Download bundle" }).click();

    await expect.poll(() => h.downloads.length).toBe(1);
    expect(h.downloads[0].filename).toBe("refund-rules-v2.zip");
    expect(h.studio.notice.message).toBe(
        "Export prepared: refund-rules-v2.zip",
    );
});

it("drops a bundle that arrives after another record opened", async () => {
    const gate = deferred<Response>();
    const h = await show({
        route: (url) => (url === `${path}/export` ? gate.wait() : undefined),
    });

    const button = page.getByRole("button", { name: "Download bundle" });
    await button.click();
    await expect.poll(() => gate.requested).toBe(true);
    await expect.element(button).toBeDisabled();
    h.studio.openDetail({ ...searchDetail, key: "capability:other" });
    gate.resolve(new Response(new Blob(["zip"]), { status: 200 }));

    await expect.element(button).toBeEnabled();
    expect(h.downloads).toEqual([]);
    expect(h.studio.notice.message).toBe("");
});

it("previews the scope of this version without activating it", async () => {
    const h = await show({
        route: (url) =>
            url === `${path}/preview`
                ? new Response(
                      JSON.stringify({
                          status: "draft",
                          lessons: [{ key: "refund-policy" }],
                      }),
                      { status: 200 },
                  )
                : undefined,
    });

    await page.getByRole("button", { name: "Preview scope" }).click();
    const form = page.getByRole("dialog", { name: "Preview scoped lessons" });
    await expect
        .element(form.getByText("Inspect this version without activating it."))
        .toBeVisible();
    await form
        .getByRole("textbox", { name: "Scope" })
        .fill('{"site":"plant-a"}');
    await form.getByRole("button", { name: "Preview lessons" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, `${path}/preview`)).toEqual({
        name: "refund-rules",
        workflow: "billing",
        scope: { site: "plant-a" },
    });
    await expect
        .element(page.getByRole("heading", { name: "1 matching lesson" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { name: "refund-policy" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Matching lesson data" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Show all lessons" }).click();
    await expect
        .element(page.getByRole("heading", { name: "Reviewed lessons" }))
        .toBeVisible();
    expect(requested(h, `${path}/activate`, "POST")).toBe(false);
});

it("resolves the active context for the lesson set's name", async () => {
    const h = await show({
        route: (url) =>
            url === "/v1/learning/context"
                ? new Response(JSON.stringify({ version: 1, lessons: [] }), {
                      status: 200,
                  })
                : undefined,
    });

    await page.getByRole("button", { name: "Resolve active context" }).click();
    const form = page.getByRole("dialog", { name: "Resolve active context" });
    await form
        .getByRole("textbox", { name: "Scope" })
        .fill('{"site":"plant-b"}');
    await form.getByRole("button", { name: "Resolve context" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, "/v1/learning/context")).toEqual({
        name: "refund-rules",
        workflow: "billing",
        scope: { site: "plant-b" },
    });
    await expect
        .element(page.getByRole("heading", { name: "0 matching lessons" }))
        .toBeVisible();
});

it("lists only this version's comparison reports", async () => {
    await show({
        setup: (h) => {
            h.studio.reports = [
                report(),
                report({ id: "0th3r00001", capability_id: "other" }),
            ];
        },
    });

    await expect
        .element(page.getByRole("button", { name: "f00d000001", exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "0th3r00001" }))
        .not.toBeInTheDocument();
});

it("opens the comparison command for this lesson set", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Compare models" }).click();

    expect(h.studio.detail).toEqual({
        key: `compare-help:${id}`,
        title: "Compare model endpoints",
        label: "CLI workflow",
        view: "compare-help",
        params: { capability: id },
    });
});

it("the comparison command of an empty report list names this lesson set", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Comparison command" }).click();

    expect(h.studio.detail?.params).toEqual({ capability: id });
});

it("a draft without an eligible report explains what activation needs", async () => {
    const h = await show();

    await expect
        .element(page.getByRole("button", { name: "Withdraw version" }))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "Activate version" }).click();

    expect(h.studio.form).toBeNull();
    expect(h.studio.notice).toMatchObject({
        message:
            "No eligible report. Run a passing HTTP comparison on customer-labeled cases first.",
        error: true,
    });
});

it("activates a draft with a passing report in a separate review", async () => {
    const h = await show({
        setup: (h) => {
            h.studio.reports = [
                report(),
                report({ id: "notel1g1b1e", activation_eligible: false }),
            ];
        },
    });

    await page.getByRole("button", { name: "Activate version" }).click();
    const form = page.getByRole("dialog", { name: "Activate lesson set" });
    await expect
        .element(form)
        .toHaveAccessibleDescription(
            "Activate refund-rules v2. This replaces the active version of this lesson set.",
        );
    const select = form.getByRole("combobox", {
        name: "Passing comparison report",
    });
    await expect.element(select).toHaveValue("f00d000001cc");
    expect(
        [...(select.element() as HTMLSelectElement).options].map(
            (o) => o.value,
        ),
    ).toEqual(["f00d000001cc"]);
    await form.getByRole("textbox", { name: "Reviewer" }).fill("Ada");
    await form
        .getByRole("checkbox", {
            name: "I reviewed this version and its customer evaluation evidence.",
        })
        .click();
    await form.getByRole("button", { name: "Activate version" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, `${path}/activate`)).toEqual({
        digest: "b".repeat(64),
        report_id: "f00d000001cc",
        reviewer: "Ada",
    });
    await expect
        .element(page.getByText("active", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Withdraw version" }))
        .toBeVisible();
    expect(h.studio.notice.message).toBe("Lesson set activated.");
});

it("withdrawing an active version asks in an alert dialog and needs a reason", async () => {
    const h = await show({ record: capability({ status: "active" }) });

    await expect
        .element(page.getByRole("button", { name: "Activate version" }))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "Withdraw version" }).click();
    const form = page.getByRole("alertdialog", { name: "Withdraw lesson set" });
    await expect.element(form).toBeVisible();
    await form.getByRole("textbox", { name: "Reviewer" }).fill("Ada");
    await form
        .getByRole("checkbox", {
            name: "I want to withdraw this active version.",
        })
        .click();
    await form.getByRole("button", { name: "Withdraw version" }).click();

    await expect.element(form).toBeVisible();
    expect(requested(h, `${path}/deactivate`, "POST")).toBe(false);
    await expect
        .element(form.getByRole("textbox", { name: "Reason" }))
        .toHaveFocus();

    await form.getByRole("textbox", { name: "Reason" }).fill("Superseded");
    await form.getByRole("button", { name: "Withdraw version" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, `${path}/deactivate`)).toEqual({
        reviewer: "Ada",
        reason: "Superseded",
        digest: "b".repeat(64),
    });
    await expect
        .element(page.getByText("retired", { exact: true }))
        .toBeVisible();
    expect(h.studio.notice.message).toBe("Lesson set withdrawn.");
});

it("lists the audit trail on request", async () => {
    await show();

    await page.getByRole("button", { name: "Audit trail" }).click();

    await expect
        .element(page.getByRole("heading", { level: 3, name: "Audit trail" }))
        .toBeVisible();
    await expect
        .element(page.getByText("capability built", { exact: true }))
        .toBeVisible();
});
