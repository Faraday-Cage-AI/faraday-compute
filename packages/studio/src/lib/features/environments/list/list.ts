import { filtered, short } from "#lib/format/index.ts";
import type { SourceEligibility } from "#lib/features/plans/types.ts";
import type {
    EnvironmentReport,
    EnvironmentWorker,
    Environments,
} from "../types.ts";

/** A saved workflow environment as `GET /v1/environments` lists it. */
export interface WorkflowEnvironmentSummary {
    id: string;
    name?: string;
    project?: string;
    evidence_kind?: string;
    tool_names?: string[];
    counts?: { train?: number; dev?: number; test?: number };
    source_eligibility?: SourceEligibility | null;
    [key: string]: unknown;
}

/** The Environments page filters, kept in `studio.consoleLists.environments`. */
export interface EnvironmentListView {
    tab: string;
    origin: string;
    status: string;
}

export type EnvironmentTab = "environments" | "comparisons";
export type EvaluationTab = "workflows" | "datasets" | "models" | "plans";

export const environmentTabs: readonly EnvironmentTab[] = [
    "environments",
    "comparisons",
];
export const evaluationTabs: readonly EvaluationTab[] = [
    "workflows",
    "datasets",
    "models",
    "plans",
];

export const originFilters: readonly [string, string][] = [
    ["", "All data"],
    ["customer", "Company data"],
    ["synthetic", "Synthetic examples"],
];

export const statusFilters: readonly [string, string][] = [
    ["", "All statuses"],
    ["active", "Active"],
    ["finished", "Finished"],
];

const activeStates = ["queued", "running", "stopping"];

const text = (value: unknown) =>
    value === undefined || value === null ? "" : String(value);

/** "Native tool calls" or "JSON actions", how a model calls the environment's tools. */
export function environmentProtocol(protocol: unknown): string {
    if (protocol === "direct_answer") return "Direct answers";
    return protocol === "native_tools" ? "Native tool calls" : "JSON actions";
}

export interface ModelContract {
    name: string;
    model_revision: string;
    chat_template_ref: string;
    chat_template_sha256: string;
}

/** The models and chat templates a comparison plan recorded, by model name. */
export function environmentContracts(plan: {
    model_contracts?: Record<string, Record<string, unknown>> | null;
}): ModelContract[] {
    return Object.entries(plan.model_contracts ?? {}).map(([name, c]) => ({
        name,
        model_revision: text(c.model_revision),
        chat_template_ref: text(c.chat_template_ref) || "Template not recorded",
        chat_template_sha256: text(c.chat_template_sha256),
    }));
}

/** A comparison run's state: the execution state when there is one, otherwise its status. */
export function comparisonState(report: EnvironmentReport): string {
    const execution = report.execution as { state?: string } | undefined;
    return text(execution?.state || report.status);
}

/** Whether a comparison run is still queued, running or stopping. */
export function comparisonActive(report: EnvironmentReport): boolean {
    return activeStates.includes(comparisonState(report));
}

export function environmentItems(
    environments: Environments,
): WorkflowEnvironmentSummary[] {
    return environments.items as WorkflowEnvironmentSummary[];
}

/** The environment's name, or its short ID when it is not loaded. */
export function environmentName(
    environments: Environments,
    id: unknown,
): string {
    const found = environmentItems(environments).find((e) => e.id === id);
    return found?.name || short(id);
}

/** Environments matching the text filter and the data-origin filter. */
export function matchingEnvironments(
    environments: Environments,
    filter: string,
    origin: string,
): WorkflowEnvironmentSummary[] {
    return filtered(
        environmentItems(environments),
        (e) =>
            `${text(e.name)} ${text(e.project)} ${e.id} ${(e.tool_names ?? []).join(" ")}`,
        filter,
    ).filter((e) => !origin || e.evidence_kind === origin);
}

/**
 * Comparison runs matching the text filter and, when `status` is given, whether they are
 * active or finished. A partial or interrupted run counts as finished, not as passed.
 */
export function matchingWorkflowReports(
    reports: readonly EnvironmentReport[],
    environments: Environments,
    filter: string,
    status = "",
    label?: (name: string) => string,
): EnvironmentReport[] {
    return filtered(
        reports,
        (r) => {
            const plan = r.plan ?? {};
            const models = (plan.spec?.models as string[] | undefined) ?? [];
            return `${text(r.id)} ${text(plan.environment_id)} ${environmentName(environments, plan.environment_id)} ${models.join(" ")} ${label ? models.map((n) => label(n)).join(" ") : ""} ${comparisonState(r)}`;
        },
        filter,
    ).filter((r) => !status || (status === "active") === comparisonActive(r));
}

/** Tool names shown in the list: the first two, and how many more there are. */
export function environmentTools(environment: WorkflowEnvironmentSummary): {
    label: string;
    more: number;
} {
    const tools = environment.tool_names ?? [];
    return {
        label: tools.slice(0, 2).join(" · ") || "Answer only",
        more: Math.max(tools.length - 2, 0),
    };
}

export function splitCounts(environment: WorkflowEnvironmentSummary): string {
    const c = environment.counts ?? {};
    return `${c.train ?? 0} / ${c.dev ?? 0} / ${c.test ?? 0}`;
}

/** "3 environments of 5": how many records the filters leave. */
export function listSummary(
    count: number,
    total: number,
    noun: string,
    active: boolean,
): string {
    return `${count} ${noun}${count === 1 ? "" : "s"}${active ? ` of ${total}` : ""}`;
}

/** What a comparison report row shows. */
export function comparisonRow(
    report: EnvironmentReport,
    environments: Environments,
) {
    const plan = report.plan ?? {};
    const spec = plan.spec ?? {};
    const models = (spec.models as string[] | undefined) ?? [];
    return {
        name: environmentName(environments, plan.environment_id),
        split: text(spec.split),
        state: comparisonState(report),
        evidence: text(plan.evidence_kind),
        models: models.join(" · "),
        responses: `${text(report.responses_received) || 0} / up to ${text(plan.maximum_model_requests)}`,
    };
}

export type WorkerState =
    "loading" | "signed-out" | "unavailable" | "ready" | "full";

/** What the comparison worker card says. */
export function workerStatus(
    worker: EnvironmentWorker | null,
    connection: {
        workspace: boolean;
        checkingSession: boolean;
        connectionIssue: string;
        connected: boolean;
    },
): {
    state: WorkerState;
    title: string;
    detail: string;
    checkedAt: string;
} {
    if (
        !connection.workspace &&
        (connection.checkingSession || connection.connectionIssue)
    )
        return {
            state: "loading",
            title: "",
            detail: "Comparison status will load when the workspace reconnects.",
            checkedAt: "",
        };
    if (!connection.connected)
        return {
            state: "signed-out",
            title: "",
            detail: "Connect to see comparison availability.",
            checkedAt: "",
        };
    const w = worker ?? {};
    const available = Boolean(w.running) && !w.last_error;
    const accepting = available && Boolean(w.accepting);
    const n = (value: unknown) => Number(value ?? 0);
    return {
        state: !available ? "unavailable" : accepting ? "ready" : "full",
        title: !available
            ? "Comparisons are unavailable"
            : accepting
              ? "Ready for comparisons"
              : "Comparison queue is full",
        detail: !available
            ? "Existing reports are still available. Ask the operator to restore the worker, then refresh."
            : `${n(w.active) - n(w.queued)} in progress · ${n(w.queued)} waiting · ${n(w.available_slots)} of ${n(w.max_active)} slots available`,
        checkedAt: text(w.checked_at),
    };
}
