import { afterEach, expect, it, vi } from "vitest";
import { inferenceKeyProvider } from "./key-provider.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const endpoint = (config: Record<string, unknown>, extra = {}) => ({
    config: { name: "endpoint", ...config },
    ...extra,
});

it("accepts personal keys only for the public OpenAI and Anthropic APIs in a secure context", () => {
    vi.stubGlobal("isSecureContext", true);
    expect(
        inferenceKeyProvider(
            endpoint({
                provider: "openai",
                base_url: "https://api.openai.com/v1",
            }),
        ),
    ).toBe("OpenAI");
    expect(
        inferenceKeyProvider(
            endpoint({
                provider: "anthropic",
                base_url: "https://api.anthropic.com/v1",
            }),
        ),
    ).toBe("Anthropic");
    expect(
        inferenceKeyProvider(
            endpoint({
                provider: "openai",
                base_url: "https://proxy.example/v1",
            }),
        ),
    ).toBe("");
    expect(
        inferenceKeyProvider(
            endpoint(
                { provider: "openai", base_url: "https://api.openai.com/v1" },
                { alias: "prod" },
            ),
        ),
    ).toBe("");
    expect(
        inferenceKeyProvider(
            endpoint({
                provider: "openai",
                base_url: "https://api.openai.com/v1",
                aws: {},
            }),
        ),
    ).toBe("");
    expect(inferenceKeyProvider(null)).toBe("");

    vi.stubGlobal("isSecureContext", false);
    expect(
        inferenceKeyProvider(
            endpoint({
                provider: "openai",
                base_url: "https://api.openai.com/v1",
            }),
        ),
    ).toBe("");
});
