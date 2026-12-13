import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    response,
} from "#lib/test/studio-harness.ts";
import { openTraceImpact } from "../open.ts";
import ImpactView from "./impact-view.svelte";
import { digest, impact, sent, trace } from "./testing/fixtures.ts";
import type { TraceImpact } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const path = "/v1/traces/trace-0001";

function show(inventory: () => Response | TraceImpact = () => impact()) {
    const h = connectHarness(createHarness());
    h.route = async (url, options) => {
        if (url === path) return h.response(200, trace());
        if (url === `${path}/impact`) {
            const result = inventory();
            return "ok" in result ? result : h.response(200, result);
        }
        if (url === `${path}/revoke` && options.method === "POST")
            return h.response(200, trace({ status: "revoked" }));
        return h.normal(url);
    };
    openTraceImpact(h.studio, "trace-0001");
    const context = studioContext(h.studio);
    render(ImpactView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    render(FormHost, { context });
    return h;
}

it("lists the work linked to the trace and opens each record", async () => {
    const h = show();

    await expect
        .element(page.getByRole("heading", { name: "Workflow environments" }))
        .toBeVisible();
    await expect
        .element(page.getByText(/Withdrawing this trace will block new use/))
        .toBeVisible();
    await expect
        .element(page.getByText("Current source approval", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Revision 2", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "approved · next approval and submission will check source permission",
            ),
        )
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Withdrawal does not delete copies outside this workspace.",
            ),
        )
        .toBeVisible();
    expect(h.studio.detail?.title).toBe("Where this trace is used");

    await page.getByRole("button", { name: "1 export receipts" }).click();
    await expect
        .element(page.getByText("export-0001", { exact: true }))
        .toBeVisible();

    await page.getByRole("button", { name: "Open shipment-env" }).click();
    expect(h.studio.detail?.key).toBe("environment:env-0001");
    await page.getByRole("button", { name: "Open shipment-draft" }).click();
    expect(h.studio.detail?.key).toBe("learning-draft:draft-0001");
    await page.getByRole("button", { name: "Open shipment-plan" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "plan:plan-0001",
        title: "shipment-plan",
    });
    await page.getByRole("button", { name: "Back to trace" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "trace:trace-0001",
        title: "check-order",
    });
});

it("says when the inventory is incomplete or the trace is not usable", async () => {
    show(() =>
        impact({
            source_usable: false,
            truncated: true,
            environments: [],
            learning_drafts: [],
            job_plans: [],
            export_ids: [],
        }),
    );

    await expect
        .element(page.getByText(/This inventory is incomplete/))
        .toBeVisible();
    await expect
        .element(
            page.getByText("This trace is not eligible for new managed use."),
        )
        .toBeVisible();
    expect(
        page.getByText("None found in this inventory.").elements(),
    ).toHaveLength(3);
});

it("keeps withdrawal available when the inventory cannot be read, then retries", async () => {
    let fail = true;
    const harness = show(() =>
        fail ? response(404, { detail: "Storage offline" }) : impact(),
    );

    await expect
        .element(
            page.getByText(
                /Affected work could not be listed\. Storage offline/,
            ),
        )
        .toBeVisible();
    expect(harness.studio.detail).toMatchObject({
        title: "Review source permission",
        label: "Inventory unavailable",
    });
    await expect
        .element(page.getByRole("button", { name: "Withdraw trace" }))
        .toBeVisible();

    fail = false;
    await page.getByRole("button", { name: "Retry inventory" }).click();
    await expect
        .element(page.getByRole("heading", { name: "Workflow environments" }))
        .toBeVisible();
    expect(harness.studio.detail).toMatchObject({
        title: "Where this trace is used",
        label: "Source permissions",
    });
});

it("withdrawing asks for a reason, sends the displayed digest and shows the trace", async () => {
    const h = show();

    await page.getByRole("button", { name: "Withdraw trace" }).click();
    const form = page.getByRole("alertdialog", {
        name: "Withdraw captured content",
    });
    await expect.element(form).toBeVisible();
    await form
        .getByRole("combobox", { name: "Reason" })
        .selectOptions("incorrect_capture");
    await form
        .getByRole("checkbox", {
            name: "Remove the stored content and block new linked use",
        })
        .click();
    await form.getByRole("button", { name: "Withdraw content" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, `${path}/revoke`)).toEqual({
        digest,
        reason: "incorrect_capture",
    });
    expect(h.calls.some((c) => c.path === "/v1/data/workspace")).toBe(true);
    expect(h.studio.detail?.key).toBe("trace:trace-0001");
    expect(h.studio.notice.message).toBe(
        "Content withdrawn. New linked use is blocked; review existing work and copies.",
    );
});
