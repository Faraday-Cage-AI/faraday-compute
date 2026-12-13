import { describe, expect, it } from "vitest";
import type { FormValues } from "#lib/forms/index.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import {
    downloadProviderConfiguration,
    openProviderSetup,
    providerChanged,
    providerConfigurationRequest,
    providerConfigurationView,
    providerFieldUpdate,
    providerFields,
    providerNote,
} from "./provider-setup.ts";
import { providerCatalog } from "./testing/fixtures.ts";
import type { ComparisonConfiguration } from "./types.ts";

const catalog = providerCatalog();

const configuration: ComparisonConfiguration = {
    source_target: "reference",
    targets: [
        {
            name: "reference",
            provider: "together",
            model: "meta-llama/Llama-3.3-70B-Instruct-Turbo",
            model_revision: "2026-01",
            base_url: "https://api.together.xyz/v1",
            api_key_env: "TOGETHER_API_KEY",
        },
        {
            name: "candidate-1",
            provider: "custom",
            model: "private-model",
            model_revision: "r7",
            base_url: "https://model.example.com/v1",
            api_key_env: "PRIVATE_MODEL_API_KEY",
        },
    ],
    max_tokens: 512,
};

describe("providerFields", () => {
    it("has the model count, five grouped model slots and the limits", () => {
        const fields = providerFields(catalog);
        const names = fields.map((field) => field.name);

        expect(names[0]).toBe("target_count");
        expect(names).toContain("provider_4");
        expect(names.slice(-4)).toEqual([
            "max_tokens",
            "timeout_seconds",
            "min_score",
            "max_regression",
        ]);
        const byName = Object.fromEntries(fields.map((f) => [f.name, f]));
        expect(byName.provider_0).toMatchObject({
            value: "together",
            group: "Reference model",
        });
        expect(byName.provider_1).toMatchObject({
            value: "custom",
            group: "Candidate 1",
        });
        expect(byName.name_2.value).toBe("candidate-2");
        expect(byName.sampling_0.advanced).toBe("Request options");
        expect(byName.max_tokens.advanced).toBe(true);
        expect(byName.provider_0.options).toEqual(
            catalog.providers.map((p) => ({ value: p.id, label: p.name })),
        );
    });
});

describe("providerFieldUpdate", () => {
    const values = (overrides: FormValues = {}): FormValues => ({
        target_count: 2,
        provider_0: "together",
        provider_1: "custom",
        provider_2: "bedrock",
        provider_3: "custom",
        provider_4: "custom",
        ...overrides,
    });

    it("hides the models past the chosen count", () => {
        const patches = providerFieldUpdate(catalog, values());
        expect(patches.model_1.hidden).toBe(false);
        expect(patches.model_2.hidden).toBe(true);
        expect(patches.provider_note_4.hidden).toBe(true);

        const three = providerFieldUpdate(catalog, values({ target_count: 3 }));
        expect(three.model_2.hidden).toBe(false);
    });

    it("shows a region for Bedrock and a URL and variable for custom endpoints only", () => {
        const patches = providerFieldUpdate(
            catalog,
            values({ target_count: 3 }),
        );
        expect(patches.region_0.hidden).toBe(true);
        expect(patches.base_url_0.hidden).toBe(true);
        expect(patches.api_key_env_0.hidden).toBe(true);
        expect(patches.base_url_1.hidden).toBe(false);
        expect(patches.api_key_env_1.hidden).toBe(false);
        expect(patches.region_1.hidden).toBe(true);
        expect(patches.region_2.hidden).toBe(false);
        expect(patches.base_url_2.hidden).toBe(true);
    });

    it("explains each chosen provider", () => {
        const patches = providerFieldUpdate(catalog, values());
        expect(patches.provider_note_0.label).toBe(
            "Uses Together's OpenAI-compatible endpoint. Credential variable: TOGETHER_API_KEY.",
        );
        expect(patches.provider_note_1.label).toBe(
            "Any OpenAI-compatible endpoint.",
        );
        expect(providerNote(catalog, "unknown")).toBe("");
    });
});

describe("providerChanged", () => {
    it("omits the temperature for JSON-action providers and uses zero otherwise", () => {
        const values: FormValues = { provider_1: "openai", sampling_1: "zero" };
        providerChanged(catalog, "provider_1", values);
        expect(values.sampling_1).toBe("default");

        values.provider_1 = "together";
        providerChanged(catalog, "provider_1", values);
        expect(values.sampling_1).toBe("zero");
    });

    it("leaves sampling alone when another field changes", () => {
        const values: FormValues = { provider_0: "openai", sampling_0: "zero" };
        providerChanged(catalog, "model_0", values);
        expect(values.sampling_0).toBe("zero");
    });
});

describe("providerConfigurationRequest", () => {
    it("sends the active models' fields, temperatures and limits, never credential values", () => {
        const body = providerConfigurationRequest({
            target_count: 2,
            provider_0: "together",
            name_0: "reference",
            model_0: "m0",
            model_revision_0: "r0",
            sampling_0: "zero",
            provider_1: "custom",
            name_1: "candidate-1",
            model_1: "m1",
            model_revision_1: "r1",
            base_url_1: "https://model.example.com/v1",
            api_key_env_1: "PRIVATE_MODEL_API_KEY",
            completion_limit_parameter_1: "max_completion_tokens",
            sampling_1: "default",
            provider_2: "custom",
            max_tokens: 512,
            timeout_seconds: 30,
            min_score: 0.9,
            max_regression: 0,
        });

        expect(body).toEqual({
            source_target: "reference",
            targets: [
                {
                    name: "reference",
                    provider: "together",
                    model: "m0",
                    model_revision: "r0",
                    temperature: 0,
                },
                {
                    name: "candidate-1",
                    provider: "custom",
                    model: "m1",
                    model_revision: "r1",
                    base_url: "https://model.example.com/v1",
                    api_key_env: "PRIVATE_MODEL_API_KEY",
                    completion_limit_parameter: "max_completion_tokens",
                    temperature: null,
                },
            ],
            max_tokens: 512,
            timeout_seconds: 30,
            min_score: 0.9,
            max_regression: 0,
        });
    });
});

function withCatalog(h: Harness) {
    h.route = async (path, options) => {
        if (path === "/v1/providers") return h.response(200, catalog);
        if (path === "/v1/providers/configuration" && options.method === "POST")
            return h.response(200, configuration);
        return h.normal(path);
    };
    return h;
}

describe("openProviderSetup", () => {
    it("opens nothing and asks to connect while Studio is not connected", async () => {
        const h = withCatalog(createHarness());
        h.studio.checkingSession = false;

        await openProviderSetup(h.studio);

        expect(h.studio.form).toBeNull();
        expect(h.studio.connectDialogOpen).toBe(true);
        expect(h.calls).toEqual([]);
    });

    it("reviews the choices, shows the configuration and keeps the draft", async () => {
        const h = withCatalog(connectHarness(createHarness()));
        h.studio.providerConfiguration = { stale: true };

        await openProviderSetup(h.studio);

        const form = h.studio.form!;
        expect(form.title).toBe("Set up model providers");
        expect(form.kind).toBe("provider-setup");
        expect(h.studio.providerConfiguration).toBeNull();
        form.state!.values.model_0 = "m0";
        form.onClose?.();
        expect(h.studio.providerDraft?.model_0).toBe("m0");

        await form.onSubmit(
            { target_count: 1, name_0: "reference", model_0: "m0" },
            undefined as unknown as HTMLFormElement,
        );
        expect(h.studio.providerConfiguration).toEqual(configuration);
        expect(h.studio.detail).toMatchObject({
            key: providerConfigurationView,
            view: providerConfigurationView,
            title: "Your comparison configuration",
            label: "Ready to download",
        });

        await openProviderSetup(h.studio);
        expect(h.studio.detail).toBeNull();
        expect(h.studio.form!.state!.values.model_0).toBe("m0");
    });

    it("discards a catalog that arrives after disconnecting", async () => {
        const h = withCatalog(connectHarness(createHarness()));
        const opening = openProviderSetup(h.studio);
        h.studio.disconnect(false);
        await expect(opening).rejects.toThrow("The connection changed");
        expect(h.studio.form).toBeNull();
    });
});

describe("downloadProviderConfiguration", () => {
    it("saves targets.json ending with a newline", async () => {
        const h = connectHarness(createHarness());
        h.studio.providerConfiguration = configuration;

        downloadProviderConfiguration(h.studio);

        expect(h.downloads.map((d) => d.filename)).toEqual(["targets.json"]);
        const text = await h.downloads[0].blob.text();
        expect(text).toBe(JSON.stringify(configuration, null, 2) + "\n");
        expect(h.studio.notice.message).toBe("Export prepared: targets.json");
    });
});
