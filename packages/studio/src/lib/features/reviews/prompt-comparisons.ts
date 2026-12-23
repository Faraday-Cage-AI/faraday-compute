import type { InferenceEndpoint } from "../inference/types.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import {
    editableCell,
    parseUpload,
    promptWithContext,
    suggest,
} from "../data/upload.ts";
import { capacity } from "../data/reply-drafts.ts";
import { isTextCell } from "../data/upload-json.ts";
import { contextLookup, type ContextLookup } from "../data/record-context.ts";

const sampleRows = [
    {
        prompt: "Reply to someone whose replacement is late.",
        context:
            "Support record. The replacement is past its promised date. No tracking update is available. The order number is missing. Our team can look up the shipment using that number.",
    },
    {
        prompt: "Reply when an invoice arrived twice.",
        context:
            "Billing record. A customer has received two copies of invoice INV-804. One charge is recorded. There is no second balance. The billing team can check a second charge if the customer sees one.",
    },
    {
        prompt: "Reply to a customer who needs a different delivery date.",
        context:
            "Dispatch record. The order has not shipped. Delivery changes depend on availability. The customer has not given a new date. Check the requested date before confirming any change.",
    },
    {
        prompt: "Tell someone their requested color is unavailable.",
        context:
            "Stock record. The requested navy bag is sold out. Black and olive are available at the same price. No restock date is known.",
    },
    {
        prompt: "Explain a delivery fee to a new customer.",
        context:
            "Pricing record. Standard delivery costs $6 per order and covers packing and transport. Pickup at the store is free. There is no minimum order.",
    },
    {
        prompt: "Write a short thank-you for a bug report.",
        context:
            "Support record. A tester reported that the export button disappears after filtering. Their steps were received. The issue has not been reproduced and there is no fix date.",
    },
];

export const samplePrompts: PromptFile = {
    plain: sampleRows.map((r) => r.prompt).join("\n"),
    withContext: sampleRows.map((r) => r.prompt + " " + r.context).join("\n"),
};
export const sampleInstructions =
    "Write only the message the customer should receive. Use one or two sentences. Use only the supplied facts. No placeholders or signature.";

export const promptPath = "/v1/data/prompt-comparisons";
export type Kind = "synthetic" | "customer";
export type Evaluation = {
    id: string;
    prompts: number;
    models: string[];
    evidence_kind: Kind;
    prompt_set: string;
    comparison_key?: string;
    created_at: string;
    completed: number;
    claimed: number;
    can_resume?: boolean;
    resume_blocked?: "missing_reply" | "operator" | null;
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
    completed?: number;
    remaining_requests?: number;
    remaining_hold_usd?: string;
};

// An old server or a second tab may have a different cursor. Never turn
// an incomplete resume quote into permission to start a new comparison.
export function pendingQuote(
    plan: Preview,
    spec: Spec,
    resume: Evaluation | null,
) {
    const start = resume?.completed ?? 0;
    const count = spec.prompts.length * 2 - start;
    const hold = resume ? plan.remaining_hold_usd : plan.hold_usd;
    if (
        plan.id !== spec.run_id ||
        !plan.approval_digest ||
        plan.endpoints.length !== 2 ||
        plan.endpoints.some((e, i) => e.name !== spec.models[i]) ||
        !hold ||
        !/^\d+(?:\.\d+)?$/.test(hold) ||
        !Number.isFinite(Number(hold)) ||
        (resume &&
            (!resume.can_resume ||
                resume.resume_blocked ||
                resume.id !== spec.run_id ||
                resume.claimed !== start ||
                !Number.isInteger(start) ||
                start < 0 ||
                count < 1 ||
                resume.prompts !== spec.prompts.length ||
                plan.completed !== start ||
                plan.remaining_requests !== count))
    )
        throw new Error(
            "Refresh the comparison and check the remaining requests.",
        );
    return { start, count, hold };
}

export function directIssue(endpoint: InferenceEndpoint, needsFunds = true) {
    if (!endpoint.enabled) return "Paused";
    if (endpoint.alias) return "Use a direct endpoint";
    if (!endpoint.digest || !endpoint.budget?.digest)
        return "Missing endpoint or budget details";
    if (needsFunds) {
        if (endpoint.requests_remaining === 0) return "Request limit reached";
        if (endpoint.budget.enabled === false) return "Budget paused";
        if (
            endpoint.funding_limit === "unavailable" ||
            !endpoint.budget.can_dispatch ||
            !(capacity(endpoint) > 0)
        )
            return "No request funding available";
    }
    return "";
}

/** The first unmet requirement. A quote still checks both endpoints together. */
export function endpointIssue(
    endpoint: InferenceEndpoint,
    kind: Kind,
    needsFunds = true,
) {
    const issue = directIssue(endpoint, needsFunds);
    if (issue) return issue;
    if (endpoint.credential_configured === false) return "Missing credentials";
    const trace = endpoint.config.trace;
    const consent = trace?.consent;
    const uses = consent?.policy?.allowed_uses;
    if (
        !consent?.fields?.includes("input") ||
        !consent.fields.includes("output") ||
        !Array.isArray(uses) ||
        !uses.includes("evaluation")
    )
        return "Prompt and reply capture unavailable for evaluation";
    if (trace?.evidence_kind !== kind) return "Different data origin";
    return "";
}

export function candidate(
    endpoint: InferenceEndpoint,
    kind: Kind,
    needsFunds = true,
) {
    return !endpointIssue(endpoint, kind, needsFunds);
}

export function promptLines(text: string, instructions = "") {
    const suffix = instructions.trim().replace(/\s*[\r\n]+\s*/g, " ");
    return text
        .split(/\r\n?|\n/)
        .map((line) => line.trim())
        .filter(Boolean)
        .map((line) => (suffix ? line + " " + suffix : line));
}

export type PromptFile = {
    lookup?: ContextLookup;
    plain: string;
    withContext?: string;
    warning?: string;
};

export function promptsFromFile(text: string, name: string): PromptFile {
    if (!text.trim() || text.includes("\uFFFD"))
        throw new Error("Choose a nonempty UTF-8 export.");
    if (name.toLowerCase().endsWith(".txt")) {
        const lines = promptLines(text);
        const problem = checkPrompts(lines);
        if (problem) throw new Error(problem);
        return { plain: lines.join("\n") };
    }
    const data = parseUpload(text, name, "prompts");
    const column = suggest(data.columns).prompt;
    if (!column) throw new Error("Include a prompt, question or input column.");
    const lines = data.inputs.map((row) => {
        const value = editableCell(row, column).trim();
        if (!value || /[\r\n]/.test(value) || !isTextCell(row.data, column))
            throw new Error(
                "Check row " +
                    row.row +
                    ". Use one line of text and remove private details.",
            );
        return value;
    });
    const plain = lines.join("\n");
    const context = data.columns.find(
        (v) => v.trim().toLowerCase() === "context",
    );
    const problem = checkPrompts(lines);
    if (context && lines.length <= 25) {
        // Prepare a complete alternative locally. Never guess at other fields
        // or attach a partial set of records to an edited list of prompts.
        const combined: string[] = [];
        for (const [i, row] of data.inputs.entries()) {
            const message = promptWithContext(row, lines[i], context);
            if (!message) {
                if (problem) throw new Error(problem);
                return {
                    plain,
                    warning:
                        "Context omitted. Check row " +
                        row.row +
                        " for missing text, private details, line breaks or length.",
                };
            }
            combined.push(message);
        }
        const invalid = checkPrompts(combined);
        if (!invalid) return { plain, withContext: combined.join("\n") };
        if (problem) throw new Error(problem);
        return { plain, warning: "Context omitted. " + invalid };
    }
    if (!context && lines.length <= 25) {
        const lookup = contextLookup(
            data,
            data.inputs.map(({ row }, i) => ({ row, prompt: lines[i] })),
        );
        // Repeated requests can have different answers in different records.
        // The final prompt list must still be unique before any preview.
        if (lookup && lines.every((line) => !checkPrompts([line])))
            return { plain, lookup };
    }
    if (problem) throw new Error(problem);
    return { plain };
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
