import { afterEach, expect, it, vi } from "vitest";
import type { FormValues } from "#lib/forms/index.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import {
    compareEnvironment,
    showEnvironmentPreview,
    startModelComparison,
} from "./actions.ts";
import { comparisonHeaders, PersonalKeyError } from "./personal-keys.ts";
import { endpoint, environment } from "./testing/fixtures.ts";
import type { ComparisonPlan } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const posts = (h: Harness) =>
    h.calls.filter((call) => call.options.method === "POST");

const field = (h: Harness, name: string) =>
    h.studio.form?.fields.find((f) => f.name === name);

function setup() {
    const h = connectHarness(createHarness());
    h.studio.endpoints = [
        endpoint("ours", {
            model: "qwen",
            provider: "custom",
            tool_calling: "native",
        }),
        endpoint("claude", {
            model: "claude",
            provider: "anthropic",
            tool_calling: "disabled",
        }),
    ];
    h.studio.environments = {
        items: [{ ...environment("ready", "Tasks") }],
        errors: [],
    };
    h.route = async (path, options) =>
        path.endsWith("/benchmark-plan")
            ? h.response(200, {
                  environment_id: path.split("/")[3],
                  spec: JSON.parse(String(options.body)),
                  blockers: [],
              })
            : h.normal(path);
    return h;
}

it("test_benchmark_entry_preserves_model_and_uses_compatible_protocol", async () => {
    const h = setup();
    startModelComparison(h.studio, "ours");
    expect(h.studio.form?.title).toBe("Benchmark models");
    expect(field(h, "models")?.value).toEqual(["ours"]);
    expect(field(h, "protocol")?.value).toBe("native_tools");
    const values: FormValues = {
        models: ["ours", "claude"],
        protocol: "native_tools",
    };
    h.studio.form?.onChange?.("models", values);
    expect(values.protocol).toBe("json_actions");
    expect(field(h, "split")?.value).toBe("dev");
    expect(field(h, "protocol")?.advanced).toBe(true);
    expect(h.studio.form?.submitLabel).toBe("Review budget");
    expect(h.studio.form?.advancedLabel).toBe("Advanced settings");
    expect(h.studio.form?.advancedOpen).toBe(false);
    expect(posts(h)).toHaveLength(0);

    h.studio.closeForm();
    h.studio.environments.items.push(
        { ...environment("blocked", "Blocked", false) },
        { ...environment("second", "Second") },
    );
    startModelComparison(h.studio, "ours");
    expect(h.studio.form).toBe(null);
    expect(h.studio.detail).toMatchObject({
        key: "comparison-choice",
        title: "Choose evaluation tasks",
        label: "New comparison",
        params: { kind: "choose", model: "ours" },
    });
    expect(() => startModelComparison(h.studio, "missing")).toThrow(
        /no longer registered/,
    );

    h.studio.endpoints = [];
    startModelComparison(h.studio);
    expect(h.studio.detail).toMatchObject({
        title: "Compare with frontier models",
        label: "Evaluations",
        params: { kind: "endpoints" },
    });
    expect(compareEnvironment(h.studio, "ready")).toBe(false);
    expect(h.studio.form).toBe(null);

    h.studio.endpoints = [endpoint("ours")];
    h.studio.environments.items = [];
    startModelComparison(h.studio);
    expect(h.studio.detail).toMatchObject({ params: { kind: "tasks" } });
    expect(posts(h)).toHaveLength(0);
});

it("test_new_comparison_only_opens_review_and_never_uses_a_blocked_source", async () => {
    const h = setup();
    h.studio.environments.items = [
        { ...environment("blocked", "blocked", false) },
        { ...environment("a", "ready") },
    ];
    startModelComparison(h.studio);
    expect(h.studio.form?.title).toBe("Benchmark models");
    expect(posts(h)).toHaveLength(0);
    await h.studio.form?.onSubmit(
        { models: ["ours"], split: "dev" },
        null as never,
    );
    expect(posts(h).map((call) => call.path)).toEqual([
        "/v1/environments/a/benchmark-plan",
    ]);
    // Submitting the form only previews; the review opens and nothing has run.
    expect(h.studio.detail).toMatchObject({
        title: "Review comparison",
        label: "No model calls made",
        view: "environment-preview",
    });
    expect(h.studio.environmentPreview).toMatchObject({
        id: "a",
        started: false,
        needsReview: false,
    });
});

it("restores earlier choices for a new review without reusing its approval", () => {
    const h = setup();
    compareEnvironment(h.studio, "ready", {
        models: ["claude", "removed"],
        split: "test",
        max_cases: 7,
        repetitions: 3,
        approved: true,
        approved_plan: "old",
    });
    expect(field(h, "models")?.value).toEqual(["claude"]);
    expect(field(h, "split")?.value).toBe("test");
    expect(field(h, "max_cases")?.value).toBe(7);
    expect(field(h, "protocol")?.value).toBe("json_actions");
    expect(h.studio.form?.advancedOpen).toBe(true);
    expect(
        h.studio.form?.fields.some((f) => f.name.startsWith("approved")),
    ).toBe(false);
});

it("rejects zero or more than four models before any request", async () => {
    const h = setup();
    compareEnvironment(h.studio, "ready");
    for (const models of [[], ["a", "b", "c", "d", "e"]])
        await expect(
            Promise.resolve(h.studio.form?.onSubmit({ models }, null as never)),
        ).rejects.toThrow("Select one to four endpoints.");
    expect(posts(h)).toHaveLength(0);
});

it("test_personal_keys_stay_out_of_preview_and_are_cleared_together", async () => {
    vi.stubGlobal("isSecureContext", true);
    const h = setup();
    h.studio.endpoints = ["openai", "anthropic"].map((provider) =>
        endpoint(provider, { provider }, { credential_configured: false }),
    );
    compareEnvironment(h.studio, "review");
    await h.studio.form?.onSubmit(
        { models: ["openai", "anthropic"] },
        null as never,
    );
    const plan = h.studio.environmentPreview?.plan as ComparisonPlan;
    expect(plan.spec?.personal_providers).toEqual(["openai", "anthropic"]);
    const providers = plan.spec?.personal_providers ?? [];

    const keys = { openai: "one-use-1", anthropic: "" };
    expect(() => comparisonHeaders("test-id", providers, keys)).toThrow(
        /Anthropic/,
    );
    try {
        comparisonHeaders("test-id", providers, keys);
    } catch (error) {
        expect(error).toBeInstanceOf(PersonalKeyError);
        expect((error as PersonalKeyError).provider).toBe("anthropic");
    }
    expect(() =>
        comparisonHeaders("test-id", providers, {
            ...keys,
            anthropic: "has space",
        }),
    ).toThrow(/Anthropic/);
    expect(() =>
        comparisonHeaders("test-id", providers, {
            ...keys,
            anthropic: "one,two",
        }),
    ).toThrow(/Anthropic/);
    keys.anthropic = "one-use-2";
    expect(() => comparisonHeaders("test-id", providers, keys, false)).toThrow(
        /secure/,
    );
    expect(comparisonHeaders("test-id", providers, keys)).toEqual({
        "Idempotency-Key": "test-id",
        "X-Faraday-OpenAI-Key": "one-use-1",
        "X-Faraday-Anthropic-Key": "one-use-2",
    });
    expect(JSON.stringify(h.studio.environmentPreview)).not.toMatch(/one-use/);
    expect(JSON.stringify(h.calls)).not.toMatch(/one-use/);
});

it("asks for no personal key when the endpoint has its own credential or is not secure", async () => {
    const h = setup();
    h.studio.endpoints = [
        endpoint(
            "openai",
            { provider: "openai" },
            { credential_configured: false },
        ),
        endpoint(
            "anthropic",
            { provider: "anthropic" },
            { credential_configured: true },
        ),
    ];
    vi.stubGlobal("isSecureContext", false);
    compareEnvironment(h.studio, "review");
    await h.studio.form?.onSubmit({ models: ["openai"] }, null as never);
    expect(
        (h.studio.environmentPreview?.plan as ComparisonPlan).spec,
    ).not.toHaveProperty("personal_providers");
    vi.stubGlobal("isSecureContext", true);
    compareEnvironment(h.studio, "review");
    await h.studio.form?.onSubmit({ models: ["anthropic"] }, null as never);
    expect(
        (h.studio.environmentPreview?.plan as ComparisonPlan).spec,
    ).not.toHaveProperty("personal_providers");
});

it("opens each preview as its own review and keeps the worker it reported", () => {
    const h = setup();
    const worker = { running: true, accepting: false };
    showEnvironmentPreview(h.studio, "env", {
        spec: { models: ["ours"] },
        worker,
    });
    const first = h.studio.environmentPreview;
    expect(h.studio.environmentWorker).toEqual(worker);
    expect(h.studio.detail?.key).toBe(`environment-preview:${first?.runId}`);
    showEnvironmentPreview(h.studio, "env", { spec: { models: ["ours"] } });
    expect(h.studio.environmentPreview?.runId).not.toBe(first?.runId);
    expect(h.studio.environmentWorker).toBe(null);
    expect(posts(h)).toHaveLength(0);
});

it("previews all held-out tasks for every model and preserves an edited request limit", async () => {
    const h = setup();
    h.studio.environments.items = [
        {
            ...environment("orders", "ready"),
            dataset_id: "approved",
            counts: { dev: 35, test: 37 },
        },
    ];
    compareEnvironment(h.studio, "orders");
    const form = h.studio.form!;
    const values: FormValues = {
        models: ["ours", "claude"],
        protocol: "direct_answer",
        split: "test",
        full_split: true,
        max_requests: 24,
    };
    form.onChange?.("full_split", values);
    expect(form.update?.(values).max_cases.hidden).toBe(true);
    expect(form.update?.(values).full_split.hint).toContain("74 requests");
    expect(values.max_requests).toBe(74);
    const submit = { ...values };
    values.max_requests = 10;
    form.onChange?.("max_requests", values);
    values.split = "dev";
    form.onChange?.("split", values);
    expect(values.max_requests).toBe(10);
    await form.onSubmit(submit, null as never);
    expect(posts(h)).toHaveLength(1);
    expect(posts(h)[0].path).toBe("/v1/environments/orders/benchmark-plan");
    const body = JSON.parse(String(posts(h)[0].options.body));
    expect(body).toMatchObject({
        models: ["ours", "claude"],
        split: "test",
        max_cases: "all",
        max_requests: 74,
    });
    expect(body).not.toHaveProperty("full_split");
});

it("requires two reviewable endpoints and pins a development-only request budget", async () => {
    const h = setup();
    const trace = {
        project: "help",
        evidence_kind: "synthetic",
        consent: {
            fields: ["output"],
            policy: { allowed_uses: ["evaluation"] },
        },
    };
    h.studio.endpoints = [
        endpoint("first", { trace }),
        endpoint("second", { trace }),
        endpoint("no-capture"),
        endpoint("other", { trace: { ...trace, project: "different" } }),
        endpoint("customer", {
            trace: { ...trace, evidence_kind: "customer" },
        }),
        endpoint("paused", { trace }, { enabled: false }),
    ];
    h.studio.environments.items[0].project = "help";
    h.studio.environments.items[0].dataset_id = "checked";
    compareEnvironment(h.studio, "ready", { blind_review: true });
    const form = h.studio.form!;
    expect(form.fields.map((field) => field.name)).toEqual([
        "models",
        "max_cases",
    ]);
    expect(field(h, "max_cases")).toMatchObject({ max: 3, value: 3 });
    for (const name of ["no-capture", "other", "customer", "paused", "first"])
        expect(form.canSubmit?.({ models: ["first", name] })).toBe(false);
    const models = ["first", "second"];
    expect(form.canSubmit?.({ models })).toBe(true);
    expect(form.canSubmit?.({ models: ["first"] })).toBe(false);
    const values = {
        models,
        split: "test",
        protocol: "json_actions",
        prompt_search: true,
        max_cases: 2,
        max_requests: 200,
    };
    const capture = { mode: "content", fields: ["output"] };
    let wrong = true;
    h.route = async (path, options) =>
        path.endsWith("/benchmark-plan")
            ? h.response(200, {
                  environment_id: "ready",
                  dataset_id: "checked",
                  approval_digest: "a".repeat(64),
                  spec: { ...JSON.parse(String(options.body)), repetitions: 1 },
                  capture_contracts: {
                      first: capture,
                      second: wrong ? { mode: "off" } : capture,
                  },
                  model_requests_made: 0,
                  maximum_model_requests: 4,
              })
            : h.normal(path);
    await expect(form.onSubmit(values, null as never)).rejects.toThrow(
        /save development replies/,
    );
    expect(h.studio.environmentPreview).toBeNull();
    wrong = false;
    await form.onSubmit(values, null as never);
    expect(posts(h).map((c) => c.path)).toEqual(
        Array(2).fill("/v1/environments/ready/benchmark-plan"),
    );
    expect(JSON.parse(String(posts(h)[1].options.body))).toEqual({
        models,
        split: "dev",
        protocol: "direct_answer",
        blind_review: true,
        max_cases: 2,
        max_requests: 4,
    });
    expect(h.studio.environmentPreview?.started).toBe(false);
});
