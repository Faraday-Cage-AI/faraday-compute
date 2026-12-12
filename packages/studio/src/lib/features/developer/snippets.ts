/** The comparison commands shown with a provider configuration and on Developer tools. */
export const compareCommands =
    "uv run faraday learn compare CAPABILITY_ID \\\n  suite.yaml targets.json --dry-run --max-requests 200\n\n# Review the preview, then use its plan_digest\nuv run faraday learn compare CAPABILITY_ID \\\n  suite.yaml targets.json --max-requests 200 \\\n  --approved-plan PLAN_DIGEST\nuv run faraday learn report REPORT_ID";

export interface CommandCard {
    title: string;
    description: string;
    code: string;
}

/**
 * The host-local commands on Developer tools, in two columns. `origin` is the page's
 * origin; the API example names the token variable and never contains a token.
 */
export function developerCommands(origin: string): CommandCard[][] {
    return [
        [
            {
                title: "Start Studio",
                description:
                    "Set FARADAY_API_TOKEN before starting the server.",
                code: "uv sync --locked --dev\nuv run faraday studio",
            },
            {
                title: "Import local sources",
                description: "Git, documents and ERP exports.",
                code: "uv run faraday data snapshot source.yaml\nuv run faraday data build dataset.yaml\nuv run faraday data verify datasets DATASET_SHA256",
            },
            {
                title: "Save learning choices",
                description:
                    "Save and resume a draft from Studio, the CLI or API.",
                code: "uv run faraday train draft examples/training-draft.yaml\nuv run faraday train list\nuv run faraday train show DRAFT_UUID\nuv run faraday train update DRAFT_UUID choices.json --expected-digest DRAFT_DIGEST\nuv run faraday train plan DRAFT_UUID compute.json --expected-digest DRAFT_DIGEST",
            },
            {
                title: "Check local datasets",
                description:
                    "Validate records, detect prompt overlap and prepare approved feedback.",
                code: "uv run faraday dataset-check train.sft.jsonl --kind sft\nuv run faraday leakage-check train.sft.jsonl test.eval.jsonl\nuv run faraday feedback-prepare feedback.jsonl approved.sft.jsonl",
            },
        ],
        [
            {
                title: "Run inference",
                description:
                    "Preview and send requests to a registered endpoint.",
                code: "uv run faraday inference register endpoint.json\nuv run faraday inference ask my-model --input-file prompt.txt --dry-run\nuv run faraday inference ask my-model --input-file prompt.txt\nuv run faraday inference requests",
            },
            {
                title: "Compare model endpoints",
                description:
                    "Set credentials on the CLI host. Preview destinations and request limits before approving the comparison.",
                code: compareCommands,
            },
            {
                title: "Export a lesson set",
                description:
                    "The export includes a standalone runtime, reviewed examples and file hashes.",
                code: 'uv run faraday learn export CAPABILITY_ID ./export\npython3 ./export/runtime.py --workflow WORKFLOW \\\n  --scope \'{"site":"plant-a"}\'',
            },
            {
                title: "Use the API",
                description: "Use an instance token for API requests.",
                code: `curl -H "Authorization: Bearer $FARADAY_API_TOKEN" \\\n  ${origin}/v1/plans`,
            },
        ],
    ];
}
