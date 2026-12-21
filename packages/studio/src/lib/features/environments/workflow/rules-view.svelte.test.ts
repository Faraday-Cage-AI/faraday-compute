import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
} from "#lib/test/studio-harness.ts";
import {
    compareEnvironment,
    showEnvironmentPreview,
} from "../comparisons/actions.ts";
import { openWorkflowRules } from "../open.ts";
import { workflowDetailViews } from "./detail-views.ts";
import { policies } from "./testing/fixtures.ts";
import type { EvaluationPolicies, EvaluationPolicy } from "./types.ts";

vi.mock("../comparisons/actions.ts", () => ({
    compareEnvironment: vi.fn(() => true),
    showEnvironmentPreview: vi.fn(),
    startModelComparison: vi.fn(),
}));

const compare = vi.mocked(compareEnvironment);
const shown = vi.mocked(showEnvironmentPreview);

beforeEach(() => {
    compare.mockClear();
    shown.mockClear();
});

afterEach(() => {
    resetShell();
    vi.unstubAllGlobals();
});

const listPath = "/v1/environments/environment/evaluation-policies";

function rule(overrides: Partial<EvaluationPolicy> = {}): EvaluationPolicy {
    return {
        id: "rules",
        name: "<b>final-test</b>",
        environment_id: "environment",
        created_at: "2026-01-02T03:04:05Z",
        run_id: null,
        comparison: { split: "test", models: ["baseline", "candidate"] },
        ...overrides,
    };
}

function setup(
    route: (
        url: string,
        init: RequestInit,
    ) => Response | Promise<Response> | undefined,
) {
    const h = connectHarness(createHarness());
    h.route = async (url, init) => (await route(url, init)) ?? h.normal(url);
    render(DetailHost, {
        props: { views: workflowDetailViews },
        context: studioContext(h.studio),
    });
    return h;
}

const dialog = () => page.getByRole("dialog");

it("test_closed_replaced_or_disconnected_rule_reads_never_reopen", async ({
    onTestFinished,
}) => {
    const warnings = vi.spyOn(console, "warn");
    onTestFinished(() => {
        warnings.mockRestore();
    });
    let reply = deferred<Response>();
    const h = setup((url) => (url === listPath ? reply.wait() : undefined));

    openWorkflowRules(h.studio, "environment");
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.closeDetail();
    reply.resolve(response(200, policies()));
    await Promise.resolve();
    expect(h.studio.detail).toBeNull();

    reply = deferred<Response>();
    openWorkflowRules(h.studio, "environment");
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.openDetail({
        key: "other",
        title: "Other",
        label: "",
        view: "other",
    });
    reply.resolve(response(200, policies()));
    await Promise.resolve();
    expect(h.studio.detail?.key).toBe("other");

    reply = deferred<Response>();
    openWorkflowRules(h.studio, "environment");
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.disconnect(false);
    reply.resolve(response(200, policies()));
    await Promise.resolve();
    expect(h.studio.detail).toBeNull();
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(0);
    expect(warnings.mock.calls.flat().join(" ")).not.toContain("derived_inert");
});

it("lists saved rules and prepares a final test while the test partition is unused", async () => {
    const data: EvaluationPolicies = {
        ...policies(),
        policies: [rule(), rule({ id: "used", name: "used", run_id: "run" })],
        truncated: true,
    };
    const h = setup((url) =>
        url === listPath ? response(200, data) : undefined,
    );
    openWorkflowRules(h.studio, "environment");

    await expect
        .element(
            dialog().getByText(
                "Freeze the model choices, test tasks and thresholds before the final comparison.",
            ),
        )
        .toBeVisible();
    await expect
        .element(dialog().getByRole("button", { name: "<b>final-test</b>" }))
        .toBeVisible();
    await expect
        .element(dialog().getByText("baseline · candidate").first())
        .toBeVisible();
    await expect.element(dialog().getByText("Ready for preview")).toBeVisible();
    await expect
        .element(dialog().getByText("Used", { exact: true }))
        .toBeVisible();
    await expect
        .element(dialog().getByText("Showing the 50 most recent rule sets."))
        .toBeVisible();
    expect(document.querySelector("[role=dialog] b")).toBeNull();

    await dialog().getByRole("button", { name: "Prepare final test" }).click();
    expect(compare).toHaveBeenCalledWith(h.studio, "environment", {
        split: "test",
    });

    await dialog().getByRole("button", { name: "Back to workflow" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "environment:environment",
        view: "environment",
    });
});

it("a used test partition has no Prepare final test and says to open its report", async () => {
    const h = setup((url) =>
        url === listPath
            ? response(200, { ...policies(), test_used: true })
            : undefined,
    );
    openWorkflowRules(h.studio, "environment");
    await expect
        .element(
            dialog().getByText(
                "This test partition has already been used. Open its saved report.",
            ),
        )
        .toBeVisible();
    await expect
        .element(dialog().getByText("No rules saved yet."))
        .toBeVisible();
    expect(
        dialog().getByRole("button", { name: "Prepare final test" }).elements(),
    ).toHaveLength(0);
});

it("a used rule opens its report and an unused one opens a preview that applies it", async () => {
    const records: Record<string, EvaluationPolicy> = {
        rules: rule(),
        used: rule({ id: "used", name: "used", run_id: "run-1" }),
    };
    const h = setup((url, init) => {
        if (url === listPath)
            return response(200, {
                ...policies(),
                policies: Object.values(records),
            });
        const id = url.match(/evaluation-policies\/(\w+)$/)?.[1];
        if (id) return response(200, records[id]);
        if (
            url === "/v1/environments/environment/benchmark-plan" &&
            init.method === "POST"
        )
            return response(200, { spec: JSON.parse(String(init.body)) });
    });
    openWorkflowRules(h.studio, "environment");

    await dialog().getByRole("button", { name: "<b>final-test</b>" }).click();
    await expect.poll(() => shown.mock.calls.length).toBe(1);
    expect(shown.mock.calls[0][1]).toBe("environment");
    expect(shown.mock.calls[0][2]).toEqual({
        spec: {
            split: "test",
            models: ["baseline", "candidate"],
            evaluation_policy_id: "rules",
        },
    });

    await dialog().getByRole("button", { name: "used" }).click();
    await expect
        .poll(() => h.studio.detail?.key)
        .toBe("environment-report:run-1");
});

it("shows why the rules could not be loaded and tries again", async () => {
    let fail = true;
    const h = setup((url) =>
        url === listPath
            ? fail
                ? response(503, { detail: "Rules are unavailable." })
                : response(200, policies())
            : undefined,
    );
    openWorkflowRules(h.studio, "environment");
    const retry = dialog().getByRole("button", { name: "Try again" });
    await expect.element(retry).toBeVisible();
    fail = false;
    await retry.click();
    await expect
        .element(dialog().getByText("No rules saved yet."))
        .toBeVisible();
    expect(h.studio.detail?.title).toBe("Evaluation rules");
});
