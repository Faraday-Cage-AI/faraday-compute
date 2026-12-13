import { comparisonProviders } from "./messages.ts";

/** A personal key that is missing or malformed. `provider` names its input. */
export class PersonalKeyError extends Error {
    readonly provider: string;

    constructor(provider: string, message: string) {
        super(message);
        this.name = "PersonalKeyError";
        this.provider = provider;
    }
}

/**
 * The headers that submit a comparison once: its run ID as the idempotency key and each
 * personal provider key. Throws before using any key when one is missing, has spaces,
 * commas or other characters outside printable ASCII, or the page is not a secure context.
 */
export function comparisonHeaders(
    runId: string,
    providers: readonly string[],
    keys: Readonly<Record<string, string>>,
    secure: unknown = globalThis.isSecureContext,
): Record<string, string> {
    const headers: Record<string, string> = { "Idempotency-Key": runId };
    for (const provider of providers) {
        const label = comparisonProviders.get(provider);
        if (!label || secure !== true)
            throw new Error("Use a secure workspace to submit personal keys.");
        const value = keys[provider] ?? "";
        if (!value || /[^!-~]|,/.test(value) || value.length > 1024)
            throw new PersonalKeyError(
                provider,
                `Enter your ${label} key without spaces.`,
            );
        headers[`X-Faraday-${label}-Key`] = value;
    }
    return headers;
}
