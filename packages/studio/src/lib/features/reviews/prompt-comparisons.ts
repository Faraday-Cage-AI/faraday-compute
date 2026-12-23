import type { InferenceEndpoint } from "../inference/types.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { editableCell, parseUpload, suggest } from "../data/upload.ts";
import { capacity } from "../data/reply-drafts.ts";

export const samplePrompts = [
    "Reply to someone whose replacement is late.",
    "Reply when an invoice arrived twice.",
    "Reply to a customer who needs a different delivery date.",
    "Tell someone their requested color is unavailable.",
    "Explain a delivery fee to a new customer.",
    "Write a short thank-you for a bug report.",
].join("\n");

export const promptPath = "/v1/data/prompt-comparisons";
export type Kind = "synthetic" | "customer";
export type Evaluation = {
    id: string;
    prompts: number;
    models: string[];
    evidence_kind: Kind;
    prompt_set: string;
    created_at: string;
    completed: number;
    claimed: number;
};
export type Spec = {
    run_id: string;
    prompts: string[];
    evidence_kind: Kind;
    models: string[];
};
export type Preview = {
    id: string;
    approval_digest: string;
    endpoints: {
        name: string;
        digest: string;
        budget_digest: string;
        revision: string;
        model: string;
        destination: string;
        data_policy: string;
        retention_days: number;
        project: string;
        budget: string;
        hold_usd: string;
    }[];
    max_tokens: number;
    hold_usd: string;
};

export function candidate(endpoint: InferenceEndpoint, kind: Kind) {
    const trace = endpoint.config.trace;
    const consent = trace?.consent;
    const uses = consent?.policy.allowed_uses;
    return Boolean(
        endpoint.enabled &&
        !endpoint.alias &&
        endpoint.digest &&
        endpoint.budget?.can_dispatch &&
        endpoint.budget.digest &&
        endpoint.credential_configured !== false &&
        capacity(endpoint) > 0 &&
        trace?.evidence_kind === kind &&
        consent?.fields?.includes("input") &&
        consent.fields.includes("output") &&
        Array.isArray(uses) &&
        uses.includes("evaluation"),
    );
}

export function promptLines(text: string) {
    return text
        .split(/\r\n?|\n/)
        .map((line) => line.trim())
        .filter(Boolean);
}

export function promptsFromFile(text: string, name: string) {
    if (!text.trim() || text.includes("\uFFFD"))
        throw new Error("Choose a nonempty UTF-8 export.");
    const lines = name.toLowerCase().endsWith(".txt")
        ? promptLines(text)
        : readPromptColumn(text, name);
    const problem = checkPrompts(lines);
    if (problem) throw new Error(problem);
    return lines.join("\n");
}

function readPromptColumn(text: string, name: string) {
    const data = parseUpload(text, name, "prompts");
    const column = suggest(data.columns).prompt;
    if (!column) throw new Error("Include a prompt, question or input column.");
    return data.inputs.map((row) => {
        const value = editableCell(row, column).trim();
        if (
            !value ||
            /[\r\n]/.test(value) ||
            typeof row.data?.[column] !== "string"
        )
            throw new Error(
                "Check row " +
                    row.row +
                    ". Use one line of text and remove private details.",
            );
        return value;
    });
}

export function checkPrompts(lines: string[]) {
    if (lines.length > 25) return "Use up to 25 prompts per comparison.";
    const seen = new Set<string>();
    for (const [index, prompt] of lines.entries()) {
        const key = prompt.toLowerCase().replace(/\s+/g, " ");
        if (seen.has(key))
            return "Remove the duplicate prompt on row " + (index + 1) + ".";
        seen.add(key);
        if (
            prompt.length > 4000 ||
            !editableCell({ row: index + 1, data: { prompt } }, "prompt")
        )
            return (
                "Check row " +
                (index + 1) +
                ". Remove private details and keep it under 4,001 characters."
            );
    }
    return "";
}

export function openComparison(studio: Studio, id: string, models: string[]) {
    if (models.length !== 2 || studio.workspace?.workspace_role === "viewer")
        return;
    studio.openDetail({
        key: "prompt-review:" + id,
        title: "Compare replies",
        label: "Blind review",
        view: "reply-review",
        params: { id, models: models.join(","), mode: "prompts" },
    });
}
