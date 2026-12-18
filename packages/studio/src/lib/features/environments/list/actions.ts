import { confirmation, slugField, type FieldSpec } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { openEnvironment } from "../open.ts";
import type {
    EnvironmentListView,
    EnvironmentTab,
    EvaluationTab,
} from "./list.ts";
import { environmentTabs, evaluationTabs } from "./list.ts";

interface SavedEnvironment {
    id: string;
    name?: string;
    spec?: { name?: string };
}

export const importFields: readonly FieldSpec[] = [
    slugField("name", "Environment name"),
    {
        name: "format",
        label: "Export format",
        value: "tasks",
        options: [
            { value: "tasks", label: "Reviewed tasks" },
            { value: "chat_traces", label: "Sequential chat and tool traces" },
        ],
        required: true,
    },
    {
        name: "content",
        label: "JSONL records",
        type: "textarea",
        rows: 7,
        required: true,
        maxLength: 1048576,
        hint: "One approved task or trace per line. Up to 1 MiB here; CLI supports 8 MiB. Download the example to see the fields.",
    },
    {
        name: "evidence_kind",
        label: "Data origin",
        value: "customer",
        options: [
            { value: "customer", label: "Company data" },
            { value: "synthetic", label: "Synthetic examples" },
        ],
        required: true,
    },
    slugField("project", "Project"),
    {
        name: "source_ref",
        label: "Source reference",
        required: true,
        maxLength: 1000,
        hint: "Export, review or dataset reference. Do not include credentials.",
    },
    {
        name: "reviewer",
        label: "Data-use approver",
        required: true,
        maxLength: 160,
    },
    {
        name: "rights_ref",
        label: "Approval reference",
        required: true,
        maxLength: 1000,
    },
    {
        name: "principals",
        label: "Permitted people or services",
        required: true,
        maxLength: 1000,
        hint: "Comma-separated identities. No wildcards.",
    },
    confirmation(
        "This export is reviewed, redacted and approved for training and evaluation.",
    ),
];

const text = (value: unknown) =>
    value === undefined || value === null ? "" : String(value);

/** The import request for reviewed workflow traces. */
export function importBody(values: Record<string, unknown>, tenant: string) {
    return {
        name: values.name,
        format: values.format,
        content: values.content,
        evidence_kind: values.evidence_kind,
        source_ref: values.source_ref,
        policy: {
            tenant,
            project: values.project,
            principals: text(values.principals)
                .split(",")
                .map((p) => p.trim())
                .filter(Boolean),
            allowed_uses: ["training", "evaluation"],
            approved_by: values.reviewer,
            rights_ref: values.rights_ref,
        },
    };
}

const savedName = (e: SavedEnvironment) => e.spec?.name || e.name;

/** Opens "Import reviewed workflow traces", which builds an environment from JSONL. */
export function openEnvironmentImport(studio: Studio): boolean {
    return studio.openForm({
        title: "Import reviewed workflow traces",
        description:
            "Keep related work in the same group, such as an order, customer or repository. Groups stay together in train, dev or test.",
        fields: importFields,
        submitLabel: "Build environment",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            const environment = await studio.post<SavedEnvironment>(
                "/v1/environments/imports",
                importBody(values, studio.workspace?.tenant ?? ""),
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            openEnvironment(studio, {
                id: environment.id,
                name: savedName(environment),
            });
            studio.notify(
                "Environment built. Training and evaluation groups are separate.",
            );
        },
    });
}

/** Creates the synthetic example environment and opens it. */
export async function tryExampleEnvironment(studio: Studio): Promise<void> {
    const epoch = studio.epoch;
    const environment = await studio.post<SavedEnvironment>(
        "/v1/environments/example",
    );
    await studio.refresh();
    if (studio.epoch !== epoch) return;
    openEnvironment(studio, {
        id: environment.id,
        name: savedName(environment),
    });
    studio.notify(
        "Synthetic environment ready. No model or live system was called.",
    );
}

/** Downloads the example JSONL that shows the import fields. */
export async function downloadEnvironmentTemplate(
    studio: Studio,
): Promise<void> {
    const epoch = studio.epoch;
    const example = await studio.api<{ content: string }>(
        "/v1/environments/example-file",
    );
    if (studio.epoch !== epoch) return;
    studio.saveBlob(
        new Blob([example.content], { type: "application/x-ndjson" }),
        "workflow-example.jsonl",
    );
}

/** Shows the workflow environment CLI commands. */
export function openEnvironmentCli(studio: Studio): void {
    studio.openDetail({
        key: "environment-cli",
        title: "Workflow environments",
        label: "CLI",
        view: "environment-cli",
    });
}

export const environmentCliCommands = [
    {
        title: "Create an environment",
        code: "faraday env example\nfaraday env build environment.yaml traces.jsonl",
    },
    {
        title: "Preview the budget",
        code: "faraday env benchmark ENV_ID --model baseline --model candidate",
    },
    {
        title: "Run after reviewing destinations and cost",
        code: "faraday env benchmark ENV_ID --model baseline --model candidate --run",
    },
    {
        title: "Check or stop a background run",
        code: "faraday env report RUN_ID\nfaraday env stop RUN_ID",
    },
];

/** Switches the Environments tab and clears the text filter. Unknown tabs are ignored. */
export function selectEnvironmentTab(studio: Studio, tab: string): void {
    if (!environmentTabs.includes(tab as EnvironmentTab)) return;
    studio.consoleLists.environments.tab = tab;
    studio.filter = "";
}

/** Switches the Evaluations tab and clears the text filter. Unknown tabs are ignored. */
export function selectEvaluationTab(studio: Studio, tab: string): void {
    if (!evaluationTabs.includes(tab as EvaluationTab)) return;
    studio.consoleLists.evals.tab = tab;
    studio.filter = "";
}

/** Clears the text, origin and status filters. Sends nothing. */
export function clearEnvironmentFilters(studio: Studio): void {
    studio.filter = "";
    const view: EnvironmentListView = studio.consoleLists.environments;
    view.origin = "";
    view.status = "";
}
