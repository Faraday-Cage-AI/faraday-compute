import { capacity } from "../data/reply-drafts.ts";
import { inferenceKeyProvider } from "../inference/key-provider.ts";
import type { InferenceEndpoint } from "../inference/types.ts";
import { comparisonHeaders } from "../environments/comparisons/personal-keys.ts";
import { comparisonProviders } from "../environments/comparisons/messages.ts";
import { directIssue, type Preview, type Spec } from "./prompt-comparisons.ts";

type Provider = "openai" | "anthropic";
type TrialEndpoint = Omit<
    Preview["endpoints"][number],
    "project" | "retention_days"
> & {
    personal_provider: Provider | null;
};
export type Trial = Omit<Preview, "endpoints"> & {
    mode: "tab";
    endpoints: TrialEndpoint[];
    prompt_digests: string[];
    evidence_kind: Spec["evidence_kind"];
};

export type Receipt = {
    id: string;
    position: number;
    request_id: string;
    reply: string | null;
    elapsed_ms: number;
    estimated_token_cost_usd: number | null;
};

export function personal(endpoint: InferenceEndpoint) {
    return endpoint.credential_configured === false
        ? inferenceKeyProvider(endpoint)
        : "";
}

export function trialCandidate(e: InferenceEndpoint) {
    return (
        !directIssue(e) &&
        e.config.trace == null &&
        (e.credential_configured !== false || !!personal(e))
    );
}

export function trialCapacity(e: InferenceEndpoint, count: number) {
    return capacity(e) >= count;
}

// A refresh can change the key route even if the immutable configuration digest stays the same.
export function matchesTrial(
    plan: Trial,
    spec: Spec,
    endpoints: InferenceEndpoint[],
) {
    return (
        plan.id === spec.run_id &&
        plan.mode === "tab" &&
        plan.evidence_kind === spec.evidence_kind &&
        plan.endpoints.length === 2 &&
        plan.endpoints.every((target, i) => {
            const endpoint = endpoints.find(
                (e) => e.config.name === spec.models[i] && !e.alias,
            );
            return (
                endpoint &&
                !directIssue(endpoint, false) &&
                endpoint.config.trace == null &&
                target.name === spec.models[i] &&
                target.digest === endpoint.digest &&
                target.model === endpoint.config.model &&
                target.revision === endpoint.config.model_revision &&
                target.destination === endpoint.config.base_url &&
                target.data_policy === endpoint.config.data_policy_ref &&
                target.budget_digest === endpoint.budget?.digest &&
                target.budget === endpoint.budget?.config.name &&
                target.hold_usd ===
                    endpoint.budget?.config.reserve_per_request_usd &&
                (endpoint.credential_configured === false
                    ? !!target.personal_provider &&
                      !!personal(endpoint) &&
                      comparisonProviders.get(target.personal_provider) ===
                          personal(endpoint)
                    : target.personal_provider === null)
            );
        })
    );
}

const digest = /^[0-9a-f]{64}$/;
function micros(value: string) {
    if (!/^\d+(\.\d{1,6})?$/.test(value)) return NaN;
    const amount = Math.round(Number(value) * 1e6);
    return Number.isSafeInteger(amount) && amount > 0 ? amount : NaN;
}
export function checkTrial(
    plan: Trial,
    spec: Spec,
    endpoints: InferenceEndpoint[],
) {
    if (
        !matchesTrial(plan, spec, endpoints) ||
        !digest.test(plan.approval_digest) ||
        plan.prompt_digests.length !== spec.prompts.length ||
        !plan.prompt_digests.every((value) => digest.test(value)) ||
        !Number.isInteger(plan.max_tokens) ||
        plan.max_tokens < 1 ||
        plan.max_tokens > 768 ||
        micros(plan.hold_usd) !==
            plan.endpoints.reduce((sum, p) => sum + micros(p.hold_usd), 0) *
                spec.prompts.length
    )
        throw new Error("Check the prompts and budget again.");
}

export function trialProviders(plan: Trial) {
    return [
        ...new Set(
            plan.endpoints.flatMap((e) =>
                e.personal_provider ? [e.personal_provider] : [],
            ),
        ),
    ];
}

// Check every key before the first billable request. Construct each request's headers separately.
export function trialKeys(plan: Trial, keys: Record<string, string>) {
    const providers = trialProviders(plan);
    comparisonHeaders(plan.id, providers, keys);
    for (const provider of providers) {
        if (
            (provider === "openai" && keys[provider].startsWith("sk-ant-")) ||
            (provider === "anthropic" && keys[provider].startsWith("sk-proj-"))
        )
            throw new Error(
                "Check that the keys match the selected providers.",
            );
    }
    return (position: number) => {
        const provider = plan.endpoints[position % 2].personal_provider;
        const headers = comparisonHeaders(
            plan.id,
            provider ? [provider] : [],
            keys,
        );
        delete headers["Idempotency-Key"];
        return headers;
    };
}
export function trialBody(plan: Trial, spec: Spec, position: number) {
    return {
        run_id: plan.id,
        models: spec.models,
        evidence_kind: spec.evidence_kind,
        prompt_digests: plan.prompt_digests,
        position,
        prompt: spec.prompts[Math.floor(position / 2)],
        approval_digest: plan.approval_digest,
        approve_one_request: true,
        personal_provider: plan.endpoints[position % 2].personal_provider,
    };
}
function nonnegative(n: number) {
    return Number.isFinite(n) && n >= 0;
}
export function checkReceipt(plan: Trial, position: number, result: Receipt) {
    if (
        result.id !== plan.id ||
        result.position !== position ||
        !result.request_id ||
        !nonnegative(result.elapsed_ms) ||
        (result.estimated_token_cost_usd !== null &&
            !nonnegative(result.estimated_token_cost_usd)) ||
        (result.reply !== null &&
            (typeof result.reply !== "string" || !result.reply.trim()))
    )
        throw new Error("Check the request history.");
}

export type Pair = { index: number; a: string; b: string; first: number };
export type Vote = "a" | "b" | "both" | "neither";

export function blindPairs(receipts: Receipt[]) {
    const pairs: Pair[] = [];
    for (let i = 0; i + 1 < receipts.length; i += 2) {
        const first = crypto.getRandomValues(new Uint8Array(1))[0] % 2;
        const a = receipts[i + first].reply;
        const b = receipts[i + 1 - first].reply;
        if (a && b) pairs.push({ index: i / 2, a, b, first });
    }
    return pairs;
}

export function results(receipts: Receipt[], pairs: Pair[], votes: Vote[]) {
    if (votes.length !== pairs.length)
        throw new Error("Review all pairs first.");
    return [0, 1].map((side) => {
        const all = receipts.filter((r) => r.position % 2 === side);
        const accepted = pairs.filter(
            (pair, i) =>
                votes[i] === "both" ||
                votes[i] === (pair.first === side ? "a" : "b"),
        ).length;
        const costs = all.map((r) => r.estimated_token_cost_usd);
        const total =
            costs.length && costs.every((value) => value !== null)
                ? costs.reduce((a, b) => a + b, 0)
                : null;
        const times = pairs
            .map((p) => receipts[p.index * 2 + side].elapsed_ms)
            .sort((a, b) => a - b);
        const percentile = (q: number) =>
            times[Math.ceil(q * times.length) - 1] ?? null;
        return {
            count: all.length,
            accepted,
            total,
            perAccepted: total !== null && accepted ? total / accepted : null,
            p50: percentile(0.5),
            p95: percentile(0.95),
        };
    });
}
