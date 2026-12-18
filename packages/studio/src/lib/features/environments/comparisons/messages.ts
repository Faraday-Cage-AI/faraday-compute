import { labelStatus } from "#lib/format/index.ts";
import type {
    CaptureContract,
    ComparisonReport,
    ComparisonSpec,
    ComparisonWorker,
    RequestEvidence,
} from "./types.ts";

/** Whether the choices repeat tasks, run them concurrently, warm up or shuffle them. */
export function environmentLoadTest(
    spec: Partial<ComparisonSpec> = {},
): boolean {
    return (
        (spec.repetitions ?? 0) > 1 ||
        (spec.concurrency ?? 0) > 1 ||
        (spec.warmup_cases ?? 0) > 0 ||
        (spec.seed ?? 0) > 0
    );
}

export function environmentProtocol(protocol: unknown): string {
    if (protocol === "direct_answer") return "Direct answers";
    return protocol === "native_tools" ? "Native tool calls" : "JSON actions";
}

export function environmentRunActive(
    report: ComparisonReport | null | undefined,
): boolean {
    return ["queued", "running", "stopping"].includes(
        report?.execution?.state ?? "",
    );
}

const runMessages: Record<string, string> = {
    queued: "Waiting for the current comparison. You can close this panel; the run stays queued.",
    running:
        "Results update as requests finish. You can leave this page and return to the report.",
    stopping:
        "Stop requested. An already-authorized request may finish. No next request will be authorized.",
    cancelled:
        "Stopped. Finished responses and budget holds are preserved below.",
    interrupted:
        "The operator restarted before this run finished. Nothing was retried. Review the saved requests and holds before continuing.",
    blocked:
        "The approved run could not start. Check source permissions, endpoint availability and budget, then preview a new comparison.",
    failed: "The runner stopped unexpectedly. Inspect saved request IDs and budget holds before starting again.",
    incomplete:
        "This run has no background worker record. Inspect its original runner and request holds before retrying.",
    completed: "Comparison complete",
    stopped:
        "The comparison stopped before finishing. Review the request outcomes below.",
};

export function environmentRunState(report: ComparisonReport): string {
    return report.execution?.state || report.status || "";
}

export function environmentRunMessage(report: ComparisonReport): string {
    if (report.retryable_timeouts)
        return "Some requests timed out. Review the cost before retrying them.";
    const reason = report.execution?.reason || report.stop_reason;
    if (reason === "source_permission_blocked")
        return "Source permission changed. No further requests were authorized. Earlier calls and their budget holds are preserved.";
    if (reason === "workflow_runtime_failed")
        return "The evaluation worker stopped before verifying the results. Request records and budget holds are saved. Review them before starting again; no model requests were retried.";
    if (reason === "run_deadline")
        return "The request deadline was reached. Authorized calls may finish; their responses and budget holds are preserved.";
    return (
        (Object.hasOwn(runMessages, environmentRunState(report))
            ? runMessages[environmentRunState(report)]
            : "") || "Inspect the saved report for this run."
    );
}

/** The live line above a report, such as "running · 1 response received · Updating automatically". */
export function environmentLiveStatus(report: ComparisonReport): string {
    const responses = report.responses_received ?? 0;
    return `${labelStatus(environmentRunState(report))} · ${responses} ${responses === 1 ? "response" : "responses"} received${environmentRunActive(report) ? " · Updating automatically" : ""}`;
}

export function stopLabel(report: ComparisonReport): string {
    if (report.execution?.state === "stopping") return "Stop requested";
    return (report.plan?.spec?.concurrency ?? 0) > 1
        ? "Stop after current requests"
        : "Stop after current request";
}

/** Shown while a report read is retried after an interrupted connection. */
export const reportRetrying = (seconds: number) =>
    `Connection interrupted. Showing the last saved result. Checking again in ${seconds} seconds. No run was retried.`;

export const reportPaused =
    "Updates paused. Use Refresh report to check the saved result. No run was retried.";

export const stopUnknown =
    "Stop outcome unknown. Refresh this report to check whether it was saved.";

const requestStatuses: Record<string, string> = {
    blocked: "Blocked before reservation",
    not_recorded: "No reservation record",
    pending: "Pending · outcome unknown",
    failed: "Response failed",
    unknown: "Outcome unknown",
    completed: "Response received",
};

export function comparisonRequestStatus(entry: RequestEvidence): string {
    return (
        (Object.hasOwn(requestStatuses, entry.status ?? "")
            ? requestStatuses[entry.status ?? ""]
            : "") || "Inspect request"
    );
}

export function comparisonRequestExplanation(entry: RequestEvidence): string {
    if (!entry.ledger_recorded)
        return entry.status === "blocked"
            ? "This attempt was rejected before a new request or money hold was reserved. Earlier requests keep their holds."
            : "An attempt ID exists, but no inference reservation is recorded. This does not prove whether an older runner finished. Inspect the original runner before trying again.";
    if (entry.status === "completed")
        return "The inference ledger recorded a response. A response alone does not establish task success or a final charge.";
    return "A request reservation exists. Its outcome or usage may be unknown. The hold remains until an operator records a charge using evidence; nothing was retried automatically.";
}

const traceFields: Record<string, string> = {
    input: "Requests",
    output: "Replies",
    calls: "Tool calls",
    outcomes: "Later outcomes",
};

export function traceFieldLabels(fields: readonly string[] = []): string {
    return fields
        .map((name) =>
            Object.hasOwn(traceFields, name) ? traceFields[name] : name,
        )
        .join(", ");
}

/** How one endpoint's comparison requests are recorded, such as "Capture off". */
export function captureSummary(capture: CaptureContract): string {
    const mode =
        capture.mode === "off"
            ? "Capture off"
            : capture.mode === "metadata"
              ? "Timing and outcome only"
              : "Selected content: " + traceFieldLabels(capture.fields);
    return capture.mode === "off"
        ? mode
        : `${mode} · ${capture.retention_days} day retention`;
}

export const comparisonProviders: ReadonlyMap<string, string> = new Map([
    ["openai", "OpenAI"],
    ["anthropic", "Anthropic"],
]);

export type WorkerCardState = "unavailable" | "ready" | "full";

/** What the comparison availability card says about `worker`. */
export function workerCard(worker: ComparisonWorker | null | undefined): {
    state: WorkerCardState;
    title: string;
    detail: string;
} {
    const available = Boolean(worker?.running && !worker.last_error);
    const accepting = available && Boolean(worker?.accepting);
    if (!available || !worker)
        return {
            state: "unavailable",
            title: "Comparisons are unavailable",
            detail: "Existing reports are still available. Ask the operator to restore the worker, then refresh.",
        };
    return {
        state: accepting ? "ready" : "full",
        title: accepting ? "Ready for comparisons" : "Comparison queue is full",
        detail: `${(worker.active ?? 0) - (worker.queued ?? 0)} in progress · ${worker.queued ?? 0} waiting · ${worker.available_slots ?? 0} of ${worker.max_active ?? 0} slots available`,
    };
}
