import { inferenceKeyProvider } from "#lib/features/inference/key-provider.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { managedTerminal } from "#lib/features/training/managed.ts";

type Catalog = Pick<Studio, "endpoints" | "inferenceAliases"> &
    Partial<Pick<Studio, "managed">>;

const providers = new Map([
    ["openai", "OpenAI"],
    ["anthropic", "Anthropic"],
    ["bedrock", "AWS Bedrock"],
    ["sagemaker", "AWS SageMaker"],
    ["gemini", "Google"],
    ["river", "River"],
    ["fireworks", "Fireworks"],
]);

const session = /^managed-([a-f\d]{32})$/i;
const sessionId = (name: string) => session.exec(name)?.[1];

/** Bind costs to the published endpoint, even when the caller selected an alias. */
export function servingRun(
    studio: Partial<Pick<Studio, "managed">>,
    endpoint?: string,
) {
    const id = endpoint && sessionId(endpoint);
    if (!id) return undefined;
    return studio.managed?.items.find(
        (run) => run.id === id && run.progress?.endpoint?.model === endpoint,
    );
}

/** Split releases choose a lane from the request ID at dispatch. */
export function fixedDestination(
    stage?: {
        percent: number;
        baseline: { endpoint: string };
        candidate: { endpoint: string };
    },
    direct?: string,
) {
    if (!stage) return direct;
    if (stage.percent === 0) return stage.baseline.endpoint;
    if (stage.percent === 100) return stage.candidate.endpoint;
    return undefined;
}

export interface ModelChoice {
    name: string;
    title: string;
    subtitle: string;
    detail: string;
    group: string;
    reason: string;
    search: string;
}

/** Endpoint names remain the wire identifiers, including on historical reports. */
function directory(studio: Catalog) {
    const runs = new Map((studio.managed?.items ?? []).map((r) => [r.id, r]));
    const aliases = new Map<string, string[]>();
    for (const a of studio.inferenceAliases?.items ?? []) {
        if (!a.enabled || a.blocker) continue;
        aliases.set(a.endpoint, [...(aliases.get(a.endpoint) ?? []), a.name]);
    }
    const prefixes = new Map<string, string>();
    for (const id of new Set([
        ...runs.keys(),
        ...studio.endpoints.map((e) => sessionId(e.config?.name)),
    ])) {
        if (!id) continue;
        const prefix = id.slice(0, 8);
        prefixes.set(prefix, prefixes.has(prefix) ? "" : id);
    }
    return (name: string, model?: string) => {
        const id = sessionId(name);
        const run = id ? runs.get(id) : undefined;
        const source = run?.serving_from ? runs.get(run.serving_from) : run;
        const request = source?.request ?? run?.request;
        const names = aliases.get(name) ?? [];
        const base =
            request?.model ||
            (model && model !== name && !sessionId(model) ? model : "");
        const title = id
            ? (request?.name && !sessionId(request.name)
                  ? request.name
                  : names[0]) ||
              base ||
              "Managed model"
            : name;
        const prefix = id?.slice(0, 8);
        const tag = prefix
            ? "#" +
              prefix +
              (prefixes.get(prefix) === "" ? "…" + id?.slice(-6) : "")
            : "";
        return { run, names, title, base, tag };
    };
}

export function modelChoices(studio: Catalog): ModelChoice[] {
    const describe = directory(studio);
    const now = Date.now() / 1000;
    return studio.endpoints
        .filter((e) => e.config?.name)
        .map((endpoint) => {
            const { name, model, provider, aws } = endpoint.config;
            const { run, names, title, base, tag } = describe(name, model);
            const host =
                providers.get(aws?.service ?? provider ?? "") ||
                (tag ? "" : provider === "custom" ? "Custom" : provider);
            const ended =
                run &&
                (managedTerminal.has(run.phase ?? "") ||
                    run.stop_requested ||
                    (run.progress?.lease_expires_at != null &&
                        run.progress.lease_expires_at <= now));
            const personal =
                endpoint.credential_configured === false &&
                inferenceKeyProvider(endpoint);
            const reason = ended
                ? "Session ended"
                : endpoint.enabled === false
                  ? "Paused"
                  : endpoint.requests_remaining === 0
                    ? "Request limit reached"
                    : endpoint.budget?.enabled === false
                      ? "Budget paused"
                      : endpoint.funded_requests === 0 ||
                          endpoint.budget?.can_dispatch === false
                        ? "Budget unavailable"
                        : "";
            const details = [base, host, personal ? "Your key" : ""];
            const subtitle = [
                ...new Set(
                    details.filter(
                        (d) => d && d.toLowerCase() !== title.toLowerCase(),
                    ),
                ),
            ].join(" · ");
            const detail = [subtitle, tag].filter(Boolean).join(" · ");
            return {
                name,
                title,
                subtitle,
                detail,
                reason,
                group:
                    tag || provider === "custom"
                        ? "Your models"
                        : "Provider models",
                search: [
                    name,
                    model,
                    title,
                    ...names,
                    run?.request?.name,
                    detail,
                    provider,
                    reason,
                ]
                    .join(" ")
                    .toLowerCase(),
            };
        });
}

/** Reports can outlive a training run or an endpoint registration. */
export function modelLabels(studio: Catalog) {
    const describe = directory(studio);
    const endpoints = new Map(
        studio.endpoints.map((e) => [e.config?.name, e.config?.model]),
    );
    return (name?: string, model?: string) => {
        if (!name) return model || "Unknown model";
        if (!sessionId(name))
            return model && name !== model ? name + " · " + model : name;
        const { title, tag } = describe(name, model ?? endpoints.get(name));
        return title + " · " + tag;
    };
}
