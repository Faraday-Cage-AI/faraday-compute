import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { showEnvironmentPreview } from "../comparisons/actions.ts";
import { downloadWorkflowRules, freezeWorkflowCriteria } from "./actions.ts";
import { criteriaValues, policies, preview } from "./testing/fixtures.ts";
import type { EvaluationPolicies } from "./types.ts";

vi.mock("../comparisons/actions.ts", () => ({
    showEnvironmentPreview: vi.fn(),
    compareEnvironment: vi.fn(),
    startModelComparison: vi.fn(),
}));

const shown = vi.mocked(showEnvironmentPreview);

beforeEach(() => {
    shown.mockReset();
    vi.stubGlobal("crypto", {
        ...globalThis.crypto,
        randomUUID: () => "rules-request",
    });
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const optionsPath =
    "/v1/environments/environment/evaluation-policies?max_cases=2";
const savePath = "/v1/environments/environment/evaluation-policies";
const planPath = "/v1/environments/environment/benchmark-plan";

function setup(options: EvaluationPolicies = policies()) {
    const h = connectHarness(createHarness());
    h.studio.environmentPreview = preview();
    h.studio.openDetail({
        key: "environment-preview",
        title: "Review comparison",
        label: "Workflow comparison",
        view: "environment-preview",
    });
    const routes = { options };
    h.route = async (url, init) => {
        if (url === optionsPath) return response(200, routes.options);
        if (url === savePath && init.method === "POST")
            return response(200, {
                id: "rule-id",
                comparison: JSON.parse(String(init.body)).comparison,
            });
        if (url === planPath && init.method === "POST")
            return response(200, { spec: JSON.parse(String(init.body)) });
        throw new Error(`No run may be submitted: ${url}`);
    };
    return h;
}

const writes = (h: Harness) =>
    h.calls
        .filter((c) => c.options.method === "POST")
        .map((c) => ({
            path: c.path,
            body: JSON.parse(String(c.options.body)),
        }));

const form = (h: Harness) => {
    const request = h.studio.form;
    if (!request) throw new Error("No form is open");
    return request;
};

const submit = (h: Harness, values: Record<string, unknown>) =>
    form(h).onSubmit(values, {} as HTMLFormElement);

it("test_save_freezes_explicit_fields_with_stable_id_and_only_opens_preview", async () => {
    const h = setup();
    await freezeWorkflowCriteria(h.studio);

    const request = form(h);
    expect(request.title).toBe("Set final-test criteria");
    expect(request.submitLabel).toBe("Save criteria");
    expect(request.advancedLabel).toBe(
        "Critical tasks, tool coverage, latency and cost",
    );
    const reviewed = request.fields.find(
        (f) => f.name === "independence_reviewed",
    );
    expect(reviewed?.required).toBe(true);
    expect(reviewed?.value).toBeFalsy();
    expect(
        request.fields.find((f) => f.name === "min_independent_groups")?.max,
    ).toBe(2);
    expect(request.fields.map((f) => f.label)).toContain(
        "code.read · minimum pass rate (%)",
    );

    await submit(h, {
        ...criteriaValues(),
        tool_0: 80,
        max_rollout_p95_ms: 100,
    });
    const [saved, planned] = writes(h);
    expect(saved.body.id).toBe("rules-request");
    expect(saved.body.approved_plan).toBe("approved");
    expect(saved.body.comparison).toEqual(preview().plan.spec);
    expect(saved.body.criteria).toMatchObject({
        min_pass_rate: "0.900000",
        min_independent_groups: 2,
        critical_tasks: ["task1"],
        tool_slices: [{ tool: "code.read", min_pass_rate: "0.800000" }],
        max_rollout_p95_ms: 100,
    });
    expect(planned.body.evaluation_policy_id).toBe("rule-id");
    expect(writes(h).map((w) => w.path)).toEqual([savePath, planPath]);
    expect(shown).toHaveBeenCalledTimes(1);
    expect(shown.mock.calls[0][1]).toBe("environment");
    expect(shown.mock.calls[0][2]).toMatchObject({
        spec: { evaluation_policy_id: "rule-id" },
    });

    await submit(h, criteriaValues());
    expect(writes(h)[2].body.id).toBe("rules-request");
});

it("test_used_test_and_replaced_save_cannot_advance_the_form", async () => {
    const h = setup({ ...policies(), test_used: true });
    await expect(freezeWorkflowCriteria(h.studio)).rejects.toThrow(
        /already used/,
    );
    expect(h.studio.form).toBeNull();

    const fresh = setup();
    await freezeWorkflowCriteria(fresh.studio);
    const reply = deferred<Response>();
    const normal = fresh.route;
    fresh.route = (url, init) =>
        url === savePath ? reply.wait() : normal(url, init);
    const pending = submit(fresh, criteriaValues());
    await expect.poll(() => reply.requested).toBe(true);
    fresh.studio.openDetail({
        key: "elsewhere",
        title: "Elsewhere",
        label: "",
        view: "other",
    });
    reply.resolve(response(200, { id: "rules", comparison: {} }));
    await pending;
    expect(writes(fresh)).toHaveLength(1);
    expect(shown).not.toHaveBeenCalled();
    expect(fresh.studio.detail?.key).toBe("elsewhere");
});

it("refuses to save once the comparison preview changed or the connection ended", async () => {
    const h = setup();
    await freezeWorkflowCriteria(h.studio);
    h.studio.environmentPreview = preview();
    await expect(submit(h, criteriaValues())).rejects.toThrow(
        "Reopen the comparison before saving criteria.",
    );
    expect(writes(h)).toHaveLength(0);
});

it("opens nothing for a development preview, a started run or frozen rules", async () => {
    for (const change of [
        (p: ReturnType<typeof preview>) => (p.plan.spec!.split = "dev"),
        (p: ReturnType<typeof preview>) => (p.started = true),
        (p: ReturnType<typeof preview>) =>
            (p.plan.evaluation_policy = { id: "rules" }),
    ]) {
        const h = setup();
        const p = preview();
        change(p);
        h.studio.environmentPreview = p;
        await freezeWorkflowCriteria(h.studio);
        expect(h.studio.form).toBeNull();
        expect(h.calls.some((c) => c.path === optionsPath)).toBe(false);
    }
});

it("drops the criteria form when another record opened while the rules loaded", async () => {
    const h = setup();
    const reply = deferred<Response>();
    h.route = () => reply.wait();
    const pending = freezeWorkflowCriteria(h.studio);
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.closeDetail();
    reply.resolve(response(200, policies()));
    await pending;
    expect(h.studio.form).toBeNull();
});

it("test_cost_plan_requires_ceiling_and_blank_does_not_select_first_plan", async () => {
    const h = setup({
        ...policies(),
        cost_plans: [
            {
                run_id: "dev",
                revision: 1,
                digest: "costs",
                spec: { models: [{ endpoint: "baseline" }] },
            },
            {
                run_id: "other",
                revision: 2,
                digest: "x",
                spec: { models: [{ endpoint: "candidate" }] },
            },
        ],
    });
    await freezeWorkflowCriteria(h.studio);
    expect(form(h).fields.find((f) => f.name === "cost_plan")?.options).toEqual(
        [
            { value: "", label: "No cost criterion" },
            { value: "0", label: "Version 1 · dev" },
        ],
    );

    await expect(
        submit(h, { ...criteriaValues(), cost_plan: "0" }),
    ).rejects.toThrow(/together/);
    expect(writes(h)).toHaveLength(0);

    await submit(h, { ...criteriaValues(), cost_plan: "" });
    expect(writes(h)[0].body.criteria.cost_plan).toBeUndefined();

    await submit(h, {
        ...criteriaValues(),
        cost_plan: "0",
        max_cost_per_pass_usd: 0,
    });
    expect(writes(h)[2].body.criteria.max_cost_per_pass_usd).toBe("0");
    expect(writes(h)[2].body.criteria.cost_plan).toEqual({
        run_id: "dev",
        revision: 1,
        digest: "costs",
    });
});

it("downloads saved rules as JSON, but not after the connection changed", async () => {
    const h = connectHarness(createHarness());
    const path = "/v1/environments/evaluation-policies/rules";
    h.route = async (url) =>
        url === path ? response(200, { id: "rules" }) : h.normal(url);
    await downloadWorkflowRules(h.studio, "rules");
    expect(h.downloads.map((d) => d.filename)).toEqual([
        "evaluation-rules-rules.json",
    ]);

    const reply = deferred<Response>();
    h.route = () => reply.wait();
    const pending = downloadWorkflowRules(h.studio, "rules");
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.disconnect(false);
    reply.resolve(response(200, { id: "rules" }));
    await expect(pending).rejects.toThrow(/connection changed/);
    expect(h.downloads).toHaveLength(1);
});
