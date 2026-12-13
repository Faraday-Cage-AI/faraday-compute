import type { OpenApiDocument, ProviderCatalog } from "../types.ts";

const operation = (
    schema: string,
    credential: "application" | "operator",
    limit: number,
    examples: Record<string, unknown>,
) => ({
    post: {
        requestBody: {
            content: {
                "application/json": {
                    schema: { $ref: `#/components/schemas/${schema}` },
                    examples,
                },
            },
        },
        "x-faraday-max-body-bytes": limit,
        "x-faraday-credential": credential,
    },
});

const trace = {
    project: "synthetic",
    workflow: "shipment-review",
    evidence_kind: "synthetic",
    source_kind: "code",
    source_ref: "synthetic:order-service",
    outcome: "completed",
    duration_ms: 12,
};

const policy = {
    tenant: "demo",
    project: "synthetic",
    principals: ["example-reviewer"],
    approved_by: "example-reviewer",
};

/** A small OpenAPI document with the four example routes, shaped like the server's. */
export function openApi(): OpenApiDocument {
    return {
        components: {
            schemas: {
                TraceIngest: {
                    required: ["project", "workflow", "trace_id"],
                },
                OutcomeIngest: {
                    required: ["outcome_id", "trace_id", "observed_at"],
                },
                SourceImport: { required: ["name", "records"] },
                EnvironmentImport: { required: ["name", "tasks"] },
            },
        },
        paths: {
            "/v1/traces": operation("TraceIngest", "application", 1048576, {
                timing: {
                    summary: "Timing only",
                    description:
                        "No request, answer, tool result or later-outcome permission is recorded.",
                    value: { ...trace, trace_id: "metadata-fixture" },
                },
                workflow: {
                    summary: "Request, tool step and outcome permission",
                    description: "Synthetic fixture with <b>content</b>.",
                    value: {
                        ...trace,
                        trace_id: "content-fixture",
                        consent: {
                            policy: { ...policy },
                            fields: ["input", "output"],
                        },
                    },
                },
            }),
            "/v1/trace-outcomes": operation(
                "OutcomeIngest",
                "application",
                65536,
                {
                    shipment: {
                        summary: "Later shipment result",
                        description: "Send the permitted workflow trace first.",
                        value: {
                            outcome_id: "outcome-fixture",
                            trace_id: "content-fixture",
                            observed_at: "2026-01-01T12:00:00Z",
                            signal: "shipment-approved",
                        },
                    },
                },
            ),
            "/v1/data/imports": operation("SourceImport", "operator", 2097152, {
                jsonl: {
                    summary: "JSONL export",
                    description: "A JSONL export.",
                    value: {
                        name: "orders",
                        format: "jsonl",
                        policy: { ...policy },
                    },
                },
                csv: {
                    summary: "CSV export",
                    description: "A CSV export.",
                    value: { name: "orders", format: "csv" },
                },
            }),
            "/v1/environments/imports": operation(
                "EnvironmentImport",
                "operator",
                1048576,
                {
                    tasks: {
                        summary: "Reviewed workflow tasks",
                        description: "Three synthetic tasks.",
                        value: { name: "shipment-review", tasks: [] },
                    },
                },
            ),
        },
    };
}

/** The provider catalog the server returns, trimmed to what the setup form reads. */
export function providerCatalog(): ProviderCatalog {
    return {
        providers: [
            {
                id: "openai",
                name: "OpenAI",
                note: "Uses the OpenAI chat completions endpoint.",
                api_key_env: "OPENAI_API_KEY",
                workflow_protocol: "json_actions",
            },
            {
                id: "together",
                name: "Together AI",
                note: "Uses Together's OpenAI-compatible endpoint.",
                api_key_env: "TOGETHER_API_KEY",
                workflow_protocol: "tool_calls",
            },
            {
                id: "bedrock",
                name: "Amazon Bedrock",
                note: "Uses the Bedrock OpenAI-compatible endpoint.",
                api_key_env: "AWS_BEARER_TOKEN_BEDROCK",
                workflow_protocol: "tool_calls",
            },
            {
                id: "custom",
                name: "Custom endpoint",
                note: "Any OpenAI-compatible endpoint.",
                api_key_env: null,
                workflow_protocol: "tool_calls",
            },
        ],
    };
}
