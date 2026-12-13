import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { planTraceEnvironment } from "../open.ts";
import EnvironmentPlanView from "./environment-plan-view.svelte";
import { approved, environmentPlan, sent, trace } from "./testing/fixtures.ts";
import type { TraceEnvironmentPlan } from "./types.ts";

beforeEach(() => {
    gotoCalls.length = 0;
});

afterEach(() => {
    vi.unstubAllGlobals();
});

function harness() {
    const h = connectHarness(createHarness());
    h.studio.traces = {
        items: [
            approved("a1"),
            approved("a2"),
            approved("b1", "invoice-review"),
            trace({ id: "p1" }),
        ],
        errors: [],
        next_cursor: null,
    };
    return h;
}

function showPreview(
    h: ReturnType<typeof harness>,
    plan: TraceEnvironmentPlan = environmentPlan(),
) {
    h.studio.traceEnvironmentPreview = {
        plan,
        epoch: h.studio.epoch,
        started: false,
    };
    h.studio.openDetail({
        key: "trace-environment-preview",
        title: plan.selection.name,
        label: "Environment preview",
        view: "trace-environment-preview",
    });
    const context = studioContext(h.studio);
    render(EnvironmentPlanView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    render(FormHost, { context });
}

it("asks for an approved example first and goes to the trace inbox", async () => {
    const h = connectHarness(createHarness());
    h.studio.traces = { items: [trace()], errors: [], next_cursor: null };

    expect(planTraceEnvironment(h.studio)).toBe(false);

    expect(h.studio.notice.message).toBe(
        "Approve an example with training and evaluation permission first.",
    );
    expect(h.studio.form).toBeNull();
    await expect.poll(() => gotoCalls).toEqual(["/studio/traces"]);
});

it("previews one workflow's reviewed examples and follows the workflow choice", async () => {
    const h = harness();
    h.route = async (url, options) =>
        url === "/v1/traces/environment-plan" && options.method === "POST"
            ? h.response(
                  200,
                  environmentPlan({
                      selection: {
                          name: "invoice-review-environment",
                          trace_ids: ["b1"],
                      },
                  }),
              )
            : h.normal(url);
    render(FormHost, { context: studioContext(h.studio) });

    expect(planTraceEnvironment(h.studio)).toBe(true);
    const form = page.getByRole("dialog", {
        name: "Build a workflow environment",
    });
    const name = form.getByRole("textbox", { name: "Environment name" });
    await expect.element(name).toHaveValue("shipment-review-environment");
    await expect
        .element(form.getByRole("checkbox", { name: /^a1-trace/ }))
        .toBeChecked();
    await expect
        .element(form.getByRole("checkbox", { name: /^a2-trace/ }))
        .toBeChecked();

    await form
        .getByRole("combobox", { name: "Reviewed workflow" })
        .selectOptions("1");
    await expect.element(name).toHaveValue("invoice-review-environment");
    await expect
        .element(form.getByRole("checkbox", { name: /^b1-trace/ }))
        .toBeChecked();
    await expect
        .element(form.getByRole("checkbox", { name: /^a1-trace/ }))
        .not.toBeInTheDocument();
    await form.getByRole("button", { name: "Preview environment" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, "/v1/traces/environment-plan")).toEqual({
        name: "invoice-review-environment",
        trace_ids: ["b1"],
    });
    expect(h.studio.traceEnvironmentPreview).toMatchObject({
        epoch: h.studio.epoch,
        started: false,
    });
    expect(h.studio.detail).toMatchObject({
        key: "trace-environment-preview",
        title: "invoice-review-environment",
        label: "Environment preview",
    });
});

it("keeps a typed name and restores an earlier selection", async () => {
    const h = harness();
    render(FormHost, { context: studioContext(h.studio) });

    planTraceEnvironment(h.studio, { name: "my-env", trace_ids: ["b1"] });
    const form = page.getByRole("dialog", {
        name: "Build a workflow environment",
    });
    await expect
        .element(form.getByRole("combobox", { name: "Reviewed workflow" }))
        .toHaveValue("1");
    await expect
        .element(form.getByRole("textbox", { name: "Environment name" }))
        .toHaveValue("my-env");
    await form
        .getByRole("combobox", { name: "Reviewed workflow" })
        .selectOptions("0");
    await expect
        .element(form.getByRole("textbox", { name: "Environment name" }))
        .toHaveValue("my-env");

    await form.getByRole("checkbox", { name: /^a1-trace/ }).click();
    await form.getByRole("checkbox", { name: /^a2-trace/ }).click();
    await form.getByRole("button", { name: "Preview environment" }).click();
    await expect
        .element(form.getByRole("alert"))
        .toHaveTextContent("Select between 1 and 100 reviewed examples.");
});

it("builds only after the separate-copy acknowledgment and opens the environment", async () => {
    const h = harness();
    h.route = async (url, options) =>
        url === "/v1/traces/environments" && options.method === "POST"
            ? h.response(200, { id: "env-built", name: "shipment" })
            : h.normal(url);
    showPreview(h);

    await expect
        .element(page.getByText("Ready to build", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText(/^12 reviewed examples\./))
        .toBeVisible();
    await expect.element(page.getByText("4 business groups")).toBeVisible();
    await expect.element(page.getByText("agreement-7")).toBeVisible();
    await expect.element(page.getByText("Answer-only examples")).toBeVisible();
    const build = page.getByRole("button", { name: "Build environment" });
    await expect.element(build).toBeDisabled();
    await page
        .getByRole("checkbox", {
            name: "I will manage retention for this environment and its exports.",
        })
        .click();
    await expect.element(build).toBeEnabled();
    await build.click();

    await expect.poll(() => h.studio.detail?.key).toBe("environment:env-built");
    const plan = environmentPlan();
    expect(sent(h, "/v1/traces/environments")).toEqual({
        ...plan.selection,
        approved_plan: plan.digest,
        acknowledge_copy: true,
    });
    expect(gotoCalls).toEqual(["/studio/environments"]);
    expect(h.studio.traceEnvironmentPreview).toBeNull();
});

it("a failed build offers a check for the saved package and a new preview", async () => {
    const h = harness();
    h.route = async (url, options) =>
        url === "/v1/traces/environments" && options.method === "POST"
            ? h.response(409, { detail: "Plan changed" })
            : h.normal(url);
    showPreview(h);

    await page
        .getByRole("checkbox", {
            name: "I will manage retention for this environment and its exports.",
        })
        .click();
    await page.getByRole("button", { name: "Build environment" }).click();

    await expect
        .element(page.getByText("Check build status", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Plan changed", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Edit selection" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Build environment" }))
        .not.toBeInTheDocument();
    expect(h.studio.notice).toMatchObject({
        message: "Plan changed",
        error: true,
    });

    await page
        .getByRole("button", { name: "Check for built environment" })
        .click();
    expect(h.studio.detail?.key).toBe("environment:env-built");
});

it("a preview that needs more groups shows its blockers and cannot be built", async () => {
    const h = harness();
    showPreview(
        h,
        environmentPlan({
            ready: false,
            blockers: [
                "The test split needs at least one more business group.",
            ],
        }),
    );

    await expect
        .element(page.getByText("More groups needed", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "The test split needs at least one more business group.",
            ),
        )
        .toBeVisible();
    await expect.element(page.getByRole("checkbox")).not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Build environment" }))
        .not.toBeInTheDocument();

    await page.getByRole("button", { name: "Edit selection" }).click();
    await expect
        .element(
            page.getByRole("dialog", { name: "Build a workflow environment" }),
        )
        .toBeVisible();
});

it("a preview from another connection cannot be built", async () => {
    const h = harness();
    showPreview(h);
    h.studio.traceEnvironmentPreview = {
        plan: environmentPlan(),
        epoch: h.studio.epoch - 1,
        started: false,
    };

    await expect
        .element(
            page.getByText("Preview the current examples before building."),
        )
        .toBeVisible();
});
