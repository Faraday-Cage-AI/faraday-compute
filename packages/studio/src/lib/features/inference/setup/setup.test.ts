import { execFileSync } from "node:child_process";
import { afterEach, describe, expect, it, vi } from "vitest";
import { providerCatalog } from "#lib/features/developer/testing/fixtures.ts";
import {
    FormState,
    parseFields,
    resolveFields,
    type FieldSpec,
    type FormValues,
} from "#lib/forms/index.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import {
    normalizeSetup,
    setupDraftFromConfig,
    setupFieldUpdate,
    setupFields,
    setupRequest,
} from "./form.ts";
import {
    checkSave,
    downloadEndpoint,
    editChoices,
    editSetup,
    recordView,
    reviewActions,
    reviewSetup,
    reviewView,
    saveSetup,
    setupCommands,
    setupOffers,
    setupStage,
    setupStageLabel,
    setupState,
    showSavedSetup,
    startInferenceSetup,
    useSetupEndpoint,
    withdrawSetup,
} from "./setup.ts";
import { setupSummary } from "./summary.ts";
import {
    bedrockConfig,
    customConfig,
    setupBudget,
    setupId,
    setupRecord,
} from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

type Mode = "success" | "lost" | "invalid" | "not-found" | "disconnect";

/** A connected Studio whose setup routes answer as `mode` says, like the legacy prelude. */
function harness() {
    const h = connectHarness(createHarness());
    const state = { mode: "success" as Mode, record: setupRecord() };
    h.route = async (path) => {
        if (path === "/v1/providers") return h.response(200, providerCatalog());
        if (path === "/v1/inference/budgets")
            return h.response(200, [setupBudget()]);
        if (path.startsWith("/v1/inference/setups")) {
            if (state.mode === "lost") throw new Error("disconnected");
            if (state.mode === "invalid")
                return h.response(422, { detail: "Fix the configuration" });
            if (state.mode === "not-found")
                return h.response(404, { detail: "missing" });
            if (state.mode === "disconnect") {
                h.studio.epoch++;
                throw new Error("disconnected");
            }
            if (path.endsWith("/withdraw"))
                return h.response(200, {
                    ...state.record,
                    status: "withdrawn",
                    revision: 2,
                });
            return h.response(200, state.record);
        }
        if (path === "/v1/inference/aliases")
            return h.response(200, {
                items: [],
                errors: [],
                next_cursor: null,
            });
        return h.normal(path);
    };
    return { h, state };
}

const setupCalls = (h: Harness) =>
    h.calls.filter((call) => call.path.startsWith("/v1/inference/setups"));

const sent = (call: Harness["calls"][number]) => ({
    path: call.path,
    method: call.options.method,
    body: call.options.body,
});

const chatOf = (h: Harness) => setupState(h.studio);

it("test_save_is_explicit_and_lost_response_retries_same_identifier_and_body", async () => {
    const { h, state } = harness();
    const config = customConfig();
    reviewSetup(h.studio, config);
    expect(setupCalls(h)).toHaveLength(0);
    expect(h.studio.detail?.view).toBe(reviewView);

    state.mode = "lost";
    await saveSetup(h.studio);
    const [first] = setupCalls(h);
    const pending = chatOf(h).setupSave!;
    expect(first.options.method).toBe("POST");
    expect(first.path).toBe("/v1/inference/setups");
    expect(JSON.parse(String(first.options.body))).toEqual({
        id: pending.id,
        config,
    });
    expect(pending.id).toMatch(/^[a-f0-9-]{36}$/);
    expect(reviewActions(pending)).toMatchObject({
        save: "Retry same save",
        check: true,
        editChoices: false,
    });

    state.mode = "not-found";
    await checkSave(h.studio);
    expect(setupCalls(h)[1].path).toBe(`/v1/inference/setups/${pending.id}`);
    expect(chatOf(h).setupSave?.notice).toMatch(/No saved record/);

    state.mode = "success";
    await saveSetup(h.studio);
    expect(sent(setupCalls(h)[2])).toEqual(sent(first));
    expect(chatOf(h).setupSave).toBeNull();
    expect(h.studio.detail?.view).toBe(recordView);
    expect(setupStageLabel(setupStage(chatOf(h).setupRecord!))).toBe(
        "Awaiting host approval",
    );
    expect(
        h.calls.every(
            (call) =>
                !call.path.includes("/apply") &&
                !call.path.includes("/completions"),
        ),
    ).toBe(true);
});

it("test_edit_pins_original_digest_and_invalid_input_stays_editable", async () => {
    const { h, state } = harness();
    const record = setupRecord();
    chatOf(h).setupEditing = record;
    reviewSetup(h.studio, { ...customConfig(), model_revision: "v2" });

    state.mode = "invalid";
    await saveSetup(h.studio);
    const [first] = setupCalls(h);
    expect(first.options.method).toBe("PATCH");
    expect(first.path).toBe(`/v1/inference/setups/${setupId}`);
    expect(JSON.parse(String(first.options.body)).expected_digest).toBe(
        record.digest,
    );
    expect(chatOf(h).setupSave?.notice).toMatch(/Fix the configuration/);
    expect(reviewActions(chatOf(h).setupSave!)).toMatchObject({
        save: "Save setup",
        editChoices: true,
    });

    state.mode = "success";
    await saveSetup(h.studio);
    expect(chatOf(h).setupSave).toBeNull();

    reviewSetup(h.studio, customConfig());
    state.mode = "disconnect";
    const before = h.studio.detail;
    await saveSetup(h.studio);
    expect(h.studio.detail).toBe(before);
    expect(chatOf(h).setupSave?.uncertain).toBeFalsy();
});

it("test_registered_and_withdrawn_states_do_not_offer_another_approval", () => {
    const registered = setupOffers(setupRecord({ status: "registered" }));
    expect(registered).toMatchObject({
        stage: "registered",
        use: true,
        commands: null,
        withdraw: false,
        edit: false,
    });
    const withdrawn = setupOffers(setupRecord({ status: "withdrawn" }));
    expect(withdrawn).toMatchObject({
        stage: "withdrawn",
        use: false,
        commands: null,
        withdraw: false,
    });
    const draft = setupOffers(setupRecord());
    expect(draft.commands?.preview).toMatch(/--expected-digest/);
    expect(draft.withdraw).toBe(true);

    const commands = setupCommands(setupRecord());
    expect(commands.approve).toBe(`${commands.preview} --approve`);
    for (const code of Object.values(commands))
        execFileSync("/bin/sh", ["-n"], { input: code });
    expect(() =>
        setupCommands(setupRecord({ digest: "$(touch /tmp/oops)" })),
    ).toThrow(/Reopen a valid saved setup/);
});

it("test_resume_restores_fields_but_preserves_imported_content_policy_in_json_editor", async () => {
    const { h } = harness();
    const record = setupRecord();
    expect(await editSetup(h.studio, record)).toBe(true);
    const providerReads = () =>
        h.calls.filter((call) => call.path === "/v1/providers").length;
    expect(providerReads()).toBe(1);
    expect(h.studio.form?.title).toBe("Edit model setup");
    expect(chatOf(h).setupDraft?.sampling).toBe("default");
    expect(chatOf(h).setupDraft?.["limits.max_output_tokens"]).toBe(64);
    const values = h.studio.form?.state?.values ?? {};
    expect(values["limits.max_output_tokens"]).toBe(64);
    expect(values.provider).toBe("custom");
    expect(values.api_key_env).toBe("MODEL_KEY");

    const imported = setupRecord({
        config: {
            ...customConfig(),
            trace: { consent: { fields: ["input"], retention_days: 7 } },
        },
    });
    await editSetup(h.studio, imported);
    expect(providerReads()).toBe(1);
    expect(h.studio.form?.title).toBe("Edit saved configuration");
    expect(h.studio.form?.fields[0].value).toEqual(imported.config);

    const fields = setupDraftFromConfig({
        ...customConfig(),
        aws: {
            account_id: "123456789012",
            region: "us-east-1",
            private_route: {
                vpc_id: "vpc-12345678",
                endpoint_id: "vpce-12345678",
                policy_sha256: "b".repeat(64),
            },
        },
    });
    expect(fields.auth_mode).toBe("iam");
    expect(fields.network_mode).toBe("private");
    expect(fields["aws.private_route.policy_sha256"]).toBe("b".repeat(64));
});

it("test_converse_profile_review_and_edit_preserve_all_destinations", () => {
    const profile = {
        identifier: "us.anthropic.claude-sonnet-4-6",
        destination_regions: ["us-east-1", "us-east-2", "us-west-2"],
        reviewed_sha256: "c".repeat(64),
    };
    const aws = {
        ...customConfig(),
        aws: {
            account_id: "123456789012",
            region: "us-east-1",
            bedrock_api: "converse",
            inference_profile: profile,
        },
    };
    const fields = setupDraftFromConfig(aws);
    expect(fields.aws_routing).toBe("profile");
    expect(fields["aws.bedrock_api"]).toBe("converse");
    expect(fields["aws.inference_profile.identifier"]).toBe(profile.identifier);
    expect(fields["aws.inference_profile.destination_regions"]).toBe(
        "us-east-1, us-east-2, us-west-2",
    );
    expect(fields["aws.inference_profile.reviewed_sha256"]).toBe(
        "c".repeat(64),
    );
    const summary = setupSummary(aws);
    const rows = Object.fromEntries(summary.rows);
    expect(rows["Processing regions"]).toBe("us-east-1, us-east-2, us-west-2");
    expect(rows["Routing review"]).toBe(
        "Digest recorded; checked before every request",
    );
});

describe("the setup form", () => {
    const catalog = providerCatalog();
    const fields = setupFields(catalog, [setupBudget()]);

    function valuesFor(changes: FormValues = {}): FormValues {
        const state = new FormState();
        state.seed(fields);
        normalizeSetup(catalog, state.values, false);
        Object.assign(state.values, changes);
        normalizeSetup(catalog, state.values, "provider" in changes);
        return state.values;
    }

    const shown = (values: FormValues) =>
        resolveFields(fields, values, (v) => setupFieldUpdate(catalog, v))
            .filter((field) => !field.hidden && field.type !== "note")
            .map((field) => field.name);

    it("starts with AWS Bedrock signed by the host's identity", () => {
        const values = valuesFor();
        expect(values.provider).toBe("bedrock");
        expect(values.tool_calling).toBe("disabled");
        const names = shown(values);
        for (const name of [
            "region",
            "auth_mode",
            "aws.account_id",
            "aws.bedrock_api",
            "aws_routing",
            "network_mode",
            "budget",
            "data_policy_ref",
        ])
            expect(names).toContain(name);
        for (const name of [
            "base_url",
            "api_key_env",
            "tool_calling",
            "reasoning_effort",
            "chat_template_ref",
            "aws.inference_profile.identifier",
            "aws.private_route.vpc_id",
            "trace.project",
        ])
            expect(names).not.toContain(name);
        const note = setupFieldUpdate(catalog, values).provider_note;
        expect(note.label).toMatch(/host's AWS identity/);
        expect(fields.find((f) => f.name === "budget")?.options?.[1]).toEqual({
            value: "pilot",
            label: "pilot · $20.00 available",
        });
    });

    it("shows region groups, private routes, API keys and trace fields when chosen", () => {
        const profile = shown(valuesFor({ aws_routing: "profile" }));
        expect(profile).toContain("aws.inference_profile.identifier");
        expect(profile).toContain("aws.inference_profile.destination_regions");
        const chat = shown(
            valuesFor({
                aws_routing: "profile",
                "aws.bedrock_api": "chat-completions",
            }),
        );
        expect(chat).not.toContain("aws_routing");
        expect(chat).not.toContain("aws.inference_profile.identifier");
        expect(chat).toContain("tool_calling");
        const vpc = shown(valuesFor({ network_mode: "private" }));
        expect(vpc).toContain("aws.private_route.vpc_id");
        expect(vpc).toContain("aws.private_route.endpoint_id");
        const key = shown(valuesFor({ auth_mode: "key" }));
        expect(key).toContain("api_key_env");
        expect(key).not.toContain("aws.account_id");
        expect(key).not.toContain("network_mode");
        const capture = shown(valuesFor({ capture_metadata: true }));
        expect(capture).toContain("trace.project");
        expect(capture).toContain("trace.evidence_kind");
    });

    it("shows a base URL, reasoning and template fields for a custom endpoint", () => {
        const values = valuesFor({ provider: "custom" });
        normalizeSetup(catalog, values, true);
        let names = shown(values);
        expect(names).toContain("base_url");
        expect(names).toContain("api_key_env");
        expect(names).toContain("reasoning_effort");
        expect(names).not.toContain("region");
        expect(names).not.toContain("chat_template_ref");
        values.tool_calling = "native";
        names = shown(values);
        expect(names).toContain("chat_template_ref");
        expect(names).toContain("chat_template_sha256");
    });

    it("resets provider defaults and follows the preset's credential variable", () => {
        const values = valuesFor();
        values.provider = "openai";
        normalizeSetup(catalog, values, true);
        expect(values.sampling).toBe("default");
        expect(values.tool_calling).toBe("disabled");
        expect(values.api_key_env).toBe("OPENAI_API_KEY");
        expect(shown(values)).not.toContain("tool_calling");

        values.provider = "custom";
        values.reasoning_effort = "high";
        normalizeSetup(catalog, values, true);
        expect(values.sampling).toBe("zero");
        expect(values.reasoning_effort).toBe("");
        expect(values.api_key_env).toBe("PRIVATE_MODEL_API_KEY");

        values.api_key_env = "MY_KEY";
        values.provider = "together";
        normalizeSetup(catalog, values, true);
        expect(values.api_key_env).toBe("MY_KEY");
    });

    function submitted(values: FormValues) {
        const data = new FormData();
        const resolved = resolveFields(fields, values, (v) =>
            setupFieldUpdate(catalog, v),
        );
        for (const field of resolved as FieldSpec[]) {
            if (field.hidden || field.type === "note") continue;
            const value = values[field.name];
            if (field.type === "checkbox") {
                if (value) data.set(field.name, "on");
            } else if (value !== null && value !== undefined)
                data.set(field.name, String(value));
        }
        return setupRequest(parseFields(data, resolved), "demo");
    }

    it("requires explicit retention and permission for evaluation capture", () => {
        const base = {
            name: "review-only",
            "aws.account_id": "123456789012",
            region: "us-east-1",
            model: "claude",
            model_revision: "v1",
            data_policy_ref: "Approved test",
            budget: "pilot",
            capture_metadata: true,
            "trace.evidence_kind": "synthetic",
            "evaluation.rights_ref": "Review-23",
            "evaluation.approved_by": "Operations",
            "evaluation.redaction_ref": "PII removed",
            "evaluation.retention_days": 2,
        };
        expect(shown(valuesFor(base))).not.toContain("evaluation.rights_ref");
        expect(submitted(valuesFor(base))).not.toHaveProperty("trace.consent");
        const opted = valuesFor({ ...base, capture_evaluation: true });
        expect(shown(opted)).toContain("evaluation.rights_ref");
        expect(submitted(opted)).toMatchObject({
            trace: {
                consent: {
                    fields: ["input", "output"],
                    retention_days: 2,
                    redaction_ref: "PII removed",
                    policy: {
                        project: "workflow-review",
                        tenant: "demo",
                        principals: ["Operations"],
                        rights_ref: "Review-23",
                        approved_by: "Operations",
                        allowed_uses: ["evaluation"],
                    },
                },
            },
        });
        expect(
            submitted({ ...opted, capture_metadata: false }),
        ).not.toHaveProperty("trace");
    });

    it("builds an AWS request with every approved destination region", () => {
        const body = submitted(
            valuesFor({
                name: "claude-orders",
                "aws.account_id": "123456789012",
                region: "us-east-1",
                aws_routing: "profile",
                "aws.inference_profile.identifier":
                    "us.anthropic.claude-sonnet-4-6",
                "aws.inference_profile.destination_regions":
                    "us-east-1, us-east-2 ,us-west-2",
                model: "anthropic.claude-sonnet-4-6",
                model_revision: "2026-01",
                data_policy_ref: "Synthetic only",
                budget: "pilot",
                capture_metadata: true,
                "trace.evidence_kind": "synthetic",
            }),
        );
        expect(body).toMatchObject({
            name: "claude-orders",
            provider: "bedrock",
            region: "us-east-1",
            budget: "pilot",
            temperature: 0,
            limits: {
                max_requests: 20,
                max_output_tokens: 512,
                max_input_chars: 16000,
                max_concurrency: 1,
                timeout_seconds: 30,
            },
            aws: {
                account_id: "123456789012",
                region: "us-east-1",
                bedrock_api: "converse",
                inference_profile: {
                    identifier: "us.anthropic.claude-sonnet-4-6",
                    destination_regions: [
                        "us-east-1",
                        "us-east-2",
                        "us-west-2",
                    ],
                },
            },
            trace: {
                project: "workflow-review",
                workflow: "shipment-review",
                evidence_kind: "synthetic",
                source_kind: "inference",
                source_ref: "inference:claude-orders",
            },
        });
        for (const key of [
            "auth_mode",
            "network_mode",
            "aws_routing",
            "sampling",
            "capture_metadata",
            "base_url",
            "api_key_env",
            "tool_calling",
        ])
            expect(body).not.toHaveProperty(key);
    });

    it("builds a key-based request without AWS settings", () => {
        const values = valuesFor({
            provider: "custom",
            base_url: "https://model.example/v1",
            model: "orders-v1",
            model_revision: "v1",
            data_policy_ref: "Synthetic only",
        });
        values.sampling = "default";
        const body = submitted(values);
        expect(body).toMatchObject({
            provider: "custom",
            base_url: "https://model.example/v1",
            api_key_env: "PRIVATE_MODEL_API_KEY",
            temperature: null,
            tool_calling: "disabled",
        });
        expect(body).not.toHaveProperty("aws");
        expect(body).not.toHaveProperty("region");
        expect(body).not.toHaveProperty("budget");
    });
});

describe("setup actions", () => {
    it("starts a new setup from an empty draft and reviews the validated configuration", async () => {
        const { h } = harness();
        chatOf(h).setupDraft = { name: "old" };
        chatOf(h).setupEditing = setupRecord();
        const config = bedrockConfig();
        const route = h.route;
        h.route = async (path, options) =>
            path === "/v1/inference/configuration"
                ? h.response(200, config)
                : route(path, options);
        expect(await startInferenceSetup(h.studio)).toBe(true);
        const form = h.studio.form!;
        expect(form.title).toBe("Add an inference endpoint");
        expect(form.submitLabel).toBe("Review endpoint");
        expect(form.state?.values.name).toBe("my-model");
        form.state!.values.name = "claude-orders";
        await form.onSubmit(
            {
                provider: "bedrock",
                name: "claude-orders",
                auth_mode: "iam",
                region: "us-east-1",
            },
            {} as HTMLFormElement,
        );
        const posted = h.calls.find(
            (call) => call.path === "/v1/inference/configuration",
        );
        expect(JSON.parse(String(posted?.options.body)).aws).toEqual({
            region: "us-east-1",
        });
        expect(h.studio.detail?.view).toBe(reviewView);
        expect(chatOf(h).configuration).toEqual(config);
        expect(chatOf(h).setupSave?.expected_digest).toBeUndefined();

        downloadEndpoint(h.studio);
        expect(h.downloads.map((d) => d.filename)).toEqual(["endpoint.json"]);
        expect((await h.downloads[0].blob.text()).endsWith("}\n")).toBe(true);

        await editChoices(h.studio);
        expect(h.studio.form?.state?.values.name).toBe("claude-orders");
    });

    it("a conflict offers only a check of the saved version", async () => {
        const { h } = harness();
        h.route = async () => h.response(409, { detail: "changed" });
        reviewSetup(h.studio, customConfig());
        await saveSetup(h.studio);
        const pending = chatOf(h).setupSave!;
        expect(pending.notice).toMatch(/This setup changed/);
        expect(reviewActions(pending)).toEqual({
            save: null,
            check: true,
            checkPrimary: true,
            editChoices: false,
        });
    });

    it("withdraws a draft pinned to its digest and explains a failure", async () => {
        const { h, state } = harness();
        showSavedSetup(h.studio, setupRecord());
        expect(withdrawSetup(h.studio)).toBe(true);
        const form = h.studio.form!;
        expect(form.danger).toBe(true);
        expect(form.fields[0].label).toBe("Withdraw this saved setup");
        await form.onSubmit({ confirmed: true }, {} as HTMLFormElement);
        const call = setupCalls(h).at(-1)!;
        expect(call.path).toBe(`/v1/inference/setups/${setupId}/withdraw`);
        expect(JSON.parse(String(call.options.body))).toEqual({
            expected_digest: "a".repeat(64),
        });
        expect(chatOf(h).setupRecord?.status).toBe("withdrawn");
        expect(withdrawSetup(h.studio)).toBe(false);

        showSavedSetup(h.studio, setupRecord());
        withdrawSetup(h.studio);
        state.mode = "invalid";
        await expect(
            h.studio.form!.onSubmit({ confirmed: true }, {} as HTMLFormElement),
        ).rejects.toThrow(
            "Fix the configuration Reopen this setup to check its saved status before retrying.",
        );
    });

    it("uses a registered endpoint after rereading endpoints", async () => {
        const { h } = harness();
        showSavedSetup(h.studio, setupRecord({ status: "registered" }));
        await useSetupEndpoint(h.studio);
        expect(
            h.calls.some((call) => call.path === "/v1/inference/endpoints"),
        ).toBe(true);
        expect(h.studio.detail).toBeNull();
        expect(h.studio.inference.view).toBe("playground");
        expect(h.studio.inference.model).toBe("orders");
    });
});
