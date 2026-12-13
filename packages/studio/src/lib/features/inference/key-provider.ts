import type { InferenceEndpoint } from "./types.ts";

/** A provider whose personal API key may be sent for one request. */
export type KeyProvider = "OpenAI" | "Anthropic";

/**
 * The provider whose personal key an endpoint accepts, or "" when it accepts none: only
 * the public OpenAI and Anthropic APIs, never an alias or AWS endpoint, and only in a
 * secure context.
 */
export function inferenceKeyProvider(
    endpoint: InferenceEndpoint | null | undefined,
): KeyProvider | "" {
    if (!endpoint || endpoint.alias || globalThis.isSecureContext !== true)
        return "";
    const config = (endpoint.config ?? {}) as Record<string, unknown>;
    if (config.aws) return "";
    if (
        config.provider === "openai" &&
        config.base_url === "https://api.openai.com/v1"
    )
        return "OpenAI";
    if (
        config.provider === "anthropic" &&
        config.base_url === "https://api.anthropic.com/v1"
    )
        return "Anthropic";
    return "";
}
