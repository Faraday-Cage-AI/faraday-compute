import type { Studio } from "#lib/state/studio.svelte.ts";
import type { TrainedModel, ModelInventory } from "./types.ts";
import { validateInventoryModel, validInventoryPage } from "./inventory.ts";

export function openModelComparison(studio: Studio, id = "", base = false) {
    showComparison(studio, base ? { id, base: "true" } : { id });
}

export function openDatasetCheckpoints(studio: Studio, dataset: string) {
    if (!/^[a-f0-9]{64}$/.test(dataset)) return;
    studio.openDetail({
        key: "compare-models:dataset:" + dataset,
        title: "Compare checkpoints",
        label: "Dataset · " + dataset.slice(0, 10),
        view: "compare-models",
        params: { dataset },
    });
}

export function openInventoryComparison(
    studio: Studio,
    [id = "", candidate = ""]: string[],
) {
    showComparison(studio, { inventory: "true", id, candidate });
}

function showComparison(studio: Studio, params: Record<string, string>) {
    studio.openDetail({
        key: `compare-models:${params.id}`,
        title: "Compare saved models",
        label: "Models",
        view: "compare-models",
        params,
    });
}

interface Metrics {
    p50_ms: number | null;
    p95_ms: number | null;
    estimated_usd_per_correct: string | null;
}
export interface Observation {
    run_id: string;
    evaluation_run_id: string;
    model_sha256: string;
    test_sha256: string | null;
    grader_sha256: string | null;
    settings_sha256: string;
    metric: string;
    has_recheck: boolean;
    latency_unit: "case" | "model_request";
    gate_passed: boolean | null;
    receipt_verified: boolean;
    scores:
        (Metrics & { passed: number; total: number; errors: number }) | null;
}
export interface Comparison {
    baseline: Observation;
    candidate: Observation;
    latest: boolean;
    reasons: string[];
    difference: (Metrics & { accuracy_points: number }) | null;
}

const issues = new Map([
    ["same_weights", "Both exports contain the same weights."],
    ["missing_scores", "A complete score is missing."],
    ["different_counts", "The runs evaluated different numbers of cases."],
    ["missing_test", "A test file could not be verified."],
    ["different_tests", "The test files differ."],
    [
        "different_settings",
        "The evaluation settings or serving workers differ.",
    ],
    ["missing_grader", "A grader version was never recorded."],
    ["different_graders", "The grader versions differ."],
    [
        "unverified_receipt",
        "An evaluation could not be verified against its run.",
    ],
]);
export const reasonText = (reason: string) =>
    issues.get(reason) ?? "The evaluations could not be matched.";

export async function readChoices(
    studio: Studio,
    before: number | null,
    inventory?: Pick<ModelInventory, "query" | "filters">,
) {
    const filters = { ...inventory?.filters, kind: "causal-lm" };
    const query = inventory?.query.trim() ?? "";
    const params = new URLSearchParams(filters);
    params.set("limit", "50");
    if (query) params.set("query", query);
    if (before) params.set("before", String(before));
    const data = await studio.api<Record<string, unknown>>(
        "/v1/trained-models?" + params,
    );
    const page = validInventoryPage({ query: "", ...data }, query, filters);
    const cursor = page.next_cursor;
    if (
        cursor !== null &&
        (!Number.isSafeInteger(cursor) || (before !== null && cursor >= before))
    )
        throw new Error("Refresh the model inventory.");
    return {
        cursor,
        errors: page.errors.length,
        choices: page.items.filter(
            (m) =>
                m.kind === "causal-lm" &&
                m.access.allowed === true &&
                !m.serving_from,
        ),
    };
}

export async function readModel(studio: Studio, id: string) {
    const m = validateInventoryModel(
        await studio.api(`/v1/trained-models/${encodeURIComponent(id)}`),
    );
    if (
        m.id !== id ||
        !m.access.allowed ||
        m.serving_from ||
        m.kind !== "causal-lm"
    )
        throw new Error("This saved model is unavailable.");
    return m;
}

// The operator reports USD per 1,000 correct to eight decimal places.
// Scale cost per correct to integers so sub-cent changes stay exact.
function costUnits(value: string, signed = false) {
    if (
        typeof value !== "string" ||
        value.length > 64 ||
        (!signed && value.startsWith("-")) ||
        !/^-?\d+(?:\.\d{1,11})?$/.test(value)
    )
        throw new Error("Invalid serving cost");
    const [whole, fraction = ""] = value.split(".");
    return BigInt(whole + fraction.padEnd(11, "0"));
}

function duration(value: number | null) {
    return (
        value === null ||
        (Number.isFinite(value) && value >= 0 && value <= 1e12)
    );
}

function validateSide(side: Observation, model: TrainedModel, latest: boolean) {
    const s = side?.scores;
    return (
        side?.run_id === model.id &&
        typeof side.receipt_verified === "boolean" &&
        typeof side.has_recheck === "boolean" &&
        (side.gate_passed === null || typeof side.gate_passed === "boolean") &&
        /^[a-f0-9]{64}$/.test(model.model_sha256 ?? "") &&
        side.model_sha256 === model.model_sha256 &&
        (model.evaluation?.dataset_sha256 == null ||
            side.test_sha256 === model.evaluation.dataset_sha256) &&
        /^[a-f0-9]{32}$/.test(side.evaluation_run_id) &&
        (side.evaluation_run_id !== model.id) ===
            (latest && side.has_recheck) &&
        (s === null ||
            (Number.isSafeInteger(s?.passed) &&
                Number.isSafeInteger(s?.total) &&
                Number.isSafeInteger(s?.errors) &&
                s.total > 0 &&
                s.total <= 1000 &&
                duration(s.p50_ms) &&
                duration(s.p95_ms) &&
                (s.p50_ms === null ||
                    s.p95_ms === null ||
                    s.p50_ms <= s.p95_ms) &&
                (s.estimated_usd_per_correct === null ||
                    (s.passed > 0 &&
                        costUnits(s.estimated_usd_per_correct) >= 0n)) &&
                s.passed >= 0 &&
                s.errors >= 0 &&
                s.passed + s.errors <= s.total))
    );
}

function verifiedChange({
    baseline: a,
    candidate: b,
    difference: d,
}: Comparison) {
    if (!a.scores || !b.scores || !d) return false;
    const points = (100 * (b.scores.passed - a.scores.passed)) / a.scores.total;
    return (
        a.model_sha256 !== b.model_sha256 &&
        a.scores.total === b.scores.total &&
        a.receipt_verified &&
        b.receipt_verified &&
        a.gate_passed !== null &&
        b.gate_passed !== null &&
        !!a.metric &&
        a.metric === b.metric &&
        ["case", "model_request"].includes(a.latency_unit) &&
        a.latency_unit === b.latency_unit &&
        (["p50_ms", "p95_ms"] as const).every((k) => {
            const from = a.scores![k],
                to = b.scores![k],
                change = d[k];
            return from === null || to === null
                ? change === null
                : change !== null &&
                      Number.isFinite(change) &&
                      Math.abs(change - (to - from)) <= 0.000001;
        }) &&
        (a.scores.estimated_usd_per_correct === null ||
        b.scores.estimated_usd_per_correct === null
            ? d.estimated_usd_per_correct === null
            : d.estimated_usd_per_correct !== null &&
              costUnits(d.estimated_usd_per_correct, true) ===
                  costUnits(b.scores.estimated_usd_per_correct) -
                      costUnits(a.scores.estimated_usd_per_correct)) &&
        (["test_sha256", "grader_sha256", "settings_sha256"] as const).every(
            (k) => a[k] === b[k] && /^[a-f0-9]{64}$/.test(a[k] ?? ""),
        ) &&
        Number.isFinite(d.accuracy_points) &&
        Math.abs(d.accuracy_points - points) <= 0.000001
    );
}

export async function readComparison(
    studio: Studio,
    a: TrainedModel,
    b: TrainedModel,
    latest: boolean,
) {
    const result = (await studio.api(
        `/v1/trained-models/${a.id}/compare/${b.id}?latest=${latest}`,
    )) as Comparison;
    return checkedComparison(result, a, b, latest);
}

function checkedComparison(
    result: Comparison,
    a: TrainedModel,
    b: TrainedModel,
    latest: boolean,
) {
    if (
        a.id === b.id ||
        result?.latest !== latest ||
        !Array.isArray(result.reasons) ||
        !validateSide(result.baseline, a, latest) ||
        !validateSide(result.candidate, b, latest) ||
        (result.reasons.length
            ? result.difference !== null
            : !verifiedChange(result))
    )
        throw new Error(
            "Comparison response does not match the selected models.",
        );
    return result;
}

export const maxCandidates = 9;

export async function readTable(
    studio: Studio,
    baseline: TrainedModel,
    candidates: TrainedModel[],
    latest: boolean,
    signal: AbortSignal,
) {
    const query = new URLSearchParams();
    for (const m of candidates) query.append("candidate", m.id);
    query.set("latest", String(latest));
    const ids = new Set([baseline.id, ...candidates.map((m) => m.id)]);
    if (
        ids.size !== candidates.length + 1 ||
        candidates.length < 2 ||
        candidates.length > maxCandidates
    )
        throw new Error("Select distinct checkpoints.");
    const reply = await studio.api<{
        baseline: Observation;
        latest: boolean;
        rows: Pick<Comparison, "candidate" | "reasons" | "difference">[];
    }>(`/v1/trained-models/${baseline.id}/comparisons?${query}`, { signal });
    if (!Array.isArray(reply?.rows) || reply.rows.length !== candidates.length)
        throw new Error("Incomplete checkpoint comparison.");
    const used = new Set([reply.baseline.evaluation_run_id]);
    const overlaps = (s: Observation) =>
        s.run_id !== s.evaluation_run_id && ids.has(s.evaluation_run_id);
    if (overlaps(reply.baseline))
        throw new Error("Unexpected baseline recheck.");
    return reply.rows.map((row, index) => {
        if (
            used.has(row.candidate.evaluation_run_id) ||
            overlaps(row.candidate)
        )
            throw new Error("Duplicate evaluation.");
        used.add(row.candidate.evaluation_run_id);
        return checkedComparison(
            { ...row, baseline: reply.baseline, latest: reply.latest },
            baseline,
            candidates[index],
            latest,
        );
    });
}

export type CheckpointOrder =
    "accuracy" | "p50_ms" | "p95_ms" | "estimated_usd_per_correct";

export function matchedRows(rows: Comparison[], order: CheckpointOrder) {
    return rows
        .filter((row) => row.difference)
        .sort((x, y) => {
            const a = x.candidate.scores!,
                b = y.candidate.scores!;
            // Matched scores always have the same denominator.
            if (order === "accuracy") return b.passed - a.passed;
            const left = a[order],
                right = b[order];
            if (left === null || right === null)
                return Number(left === null) - Number(right === null);
            if (typeof left === "string" && typeof right === "string")
                return Number(costUnits(left) - costUnits(right));
            return Number(left) - Number(right);
        });
}

export async function readBase(
    studio: Studio,
    model: TrainedModel,
    latest: boolean,
) {
    const reply = await studio.api<{
        run_id: string;
        base_sha256: string;
        checkpoint_sha256: string;
        test_sha256: string | null;
        latest: boolean;
        comparison: Comparison | null;
    }>(`/v1/trained-models/${model.id}/compare/base?latest=${latest}`);
    if (
        reply?.run_id !== model.id ||
        reply.latest !== latest ||
        !/^[a-f0-9]{64}$/.test(reply.base_sha256) ||
        reply.base_sha256 !== model.base_sha256 ||
        reply.checkpoint_sha256 !== model.model_sha256 ||
        reply.test_sha256 !== (model.evaluation?.dataset_sha256 ?? null)
    )
        throw new Error("The test file or model has changed.");
    const result = reply.comparison;
    if (result === null) return null;
    if (
        result.baseline?.has_recheck ||
        result.baseline?.test_sha256 !== reply.test_sha256 ||
        result.candidate?.test_sha256 !== reply.test_sha256
    )
        throw new Error("The saved base check is incomplete.");
    const original = {
        ...model,
        id: result.baseline.run_id,
        model_sha256: reply.base_sha256,
    };
    return checkedComparison(result, original, model, latest);
}

const signed = (value: number, digits: number) =>
    value.toLocaleString("en-US", {
        maximumFractionDigits: digits,
        signDisplay: "exceptZero",
    });
export function ms(value: number | null | undefined, change = false) {
    if (typeof value !== "number" || !Number.isFinite(value)) return "—";
    return (
        (change
            ? signed(value, 2)
            : value.toLocaleString("en-US", { maximumFractionDigits: 2 })) +
        " ms"
    );
}
export function price(value: string | null | undefined, change = false) {
    if (!value || !Number.isFinite(Number(value))) return "—";
    return Number(value).toLocaleString("en-US", {
        style: "currency",
        currency: "USD",
        minimumFractionDigits: 2,
        maximumFractionDigits: 11,
        signDisplay: change ? "exceptZero" : "auto",
    });
}
export function accuracy(side: Observation) {
    const s = side.scores;
    if (!s) return "—";
    return (s.passed / s.total).toLocaleString("en-US", {
        style: "percent",
        maximumFractionDigits: 2,
    });
}
export function points(value: number) {
    return signed(value, 2) + " pp";
}
