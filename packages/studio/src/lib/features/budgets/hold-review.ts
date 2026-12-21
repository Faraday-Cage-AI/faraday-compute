import { managedMicros } from "#lib/features/training/managed.ts";
import { short } from "#lib/format/index.ts";
import { kinds, type Summary } from "./budget.ts";

export const statuses = {
    request: ["completed", "pending", "failed", "unknown"],
    compute: ["active", "needs_cleanup", "needs_evidence"],
};
export type Ledger = keyof typeof statuses;
type Balance = { count: number; held_usd: string };
type Reservation = {
    project: string;
    status: string;
    held_usd: string;
};
type Run = Reservation & {
    run_id: string;
    kind: Exclude<keyof typeof kinds, "inference">;
    profile: string;
    created_at: string;
    billing_status?: keyof typeof billingLabels;
};
type Request = Reservation & {
    request_id: string;
    endpoint: string;
    budget: string;
    started_at: string;
    review_required: boolean;
};
export type Report = {
    total: Balance;
    by_status: Record<string, Balance>;
    project: string | null;
    profile?: string | null;
    status: string | null;
    next_after: number | null;
    items: (Request | Run)[];
};

export const billingLabels = {
    ready: "Eligible for AWS query",
    pending: "Waiting for shutdown",
    other_provider: "Outside SageMaker",
    check_receipt: "Check the run receipt",
    archived: "Use archived billing records",
    today: "Check after midnight UTC",
};

function entry(row: Run) {
    return row.run_id + (row.kind === "training" ? ":training" : ":serving");
}

export function awsBillingEntries(report: Report) {
    const entries: string[] = [];
    let micros = 0n;
    for (const row of report.items) {
        if ("run_id" in row && row.billing_status === "ready") {
            entries.push(entry(row));
            micros += managedMicros(row.held_usd);
        }
    }
    return { entries, held: Number(micros) / 1_000_000 };
}

export function label(status: string) {
    switch (status) {
        case "active":
            return "Open";
        case "needs_cleanup":
            return "Check shutdown";
        case "needs_evidence":
            return "Check charge";
        default:
            return status || "All";
    }
}

export function receipt(item: Run | Request) {
    if ("run_id" in item) {
        return {
            title: kinds[item.kind] + " · " + short(item.run_id),
            group: item.profile,
            time: item.created_at,
            action: "Open run",
        };
    }
    return {
        title: item.endpoint + " · " + short(item.request_id),
        group: item.budget,
        time: item.started_at,
        action: "Open request",
    };
}

export function validateReport(
    data: Report,
    ledger: Ledger,
    project: string,
    profile: string,
    status: string,
    after: number,
    billing = false,
) {
    const keys = statuses[ledger];
    const compute = ledger === "compute";
    if (
        data.project !== (project || null) ||
        (compute && data.profile !== (profile || null)) ||
        data.status !== (status || null) ||
        !Number.isSafeInteger(data.total.count) ||
        Object.keys(data.by_status).length !== keys.length ||
        keys.some(
            (k) =>
                !Number.isSafeInteger(data.by_status[k].count) ||
                data.by_status[k].count < 0,
        ) ||
        keys.reduce(
            (n, k) => n + managedMicros(data.by_status[k].held_usd),
            0n,
        ) !== managedMicros(data.total.held_usd) ||
        keys.reduce((n, k) => n + data.by_status[k].count, 0) !==
            data.total.count ||
        !Array.isArray(data.items) ||
        data.items.length > 10 ||
        data.items.some(
            (row) =>
                !keys.includes(row.status) ||
                (project && row.project !== project) ||
                (status && row.status !== status) ||
                managedMicros(row.held_usd) === 0n ||
                ("run_id" in row
                    ? !compute ||
                      typeof row.run_id !== "string" ||
                      !/^[a-f0-9]{32}$/.test(row.run_id) ||
                      !["training", "serving", "evaluation"].includes(
                          row.kind,
                      ) ||
                      !row.profile ||
                      (profile && row.profile !== profile)
                    : compute || !row.request_id),
        ) ||
        (data.next_after !== null &&
            (!Number.isSafeInteger(data.next_after) ||
                data.next_after <= after ||
                data.items.length !== 10))
    ) {
        throw new Error("Invalid hold report");
    }
    if (billing) {
        const entries = new Set<string>();
        for (const row of data.items) {
            if (
                !profile ||
                !("run_id" in row) ||
                typeof row.billing_status !== "string" ||
                !Object.hasOwn(billingLabels, row.billing_status) ||
                (row.billing_status === "pending") !==
                    (row.status !== "needs_evidence") ||
                entries.has(entry(row))
            )
                throw new Error("Invalid AWS billing eligibility");
            entries.add(entry(row));
        }
    }
    return data;
}

/** Scope totals are independent of the selected outcome and page. */
export function matchesBudget(
    summary: Summary,
    report: Report,
    ledger: Ledger,
) {
    const scope = report.project
        ? summary.project_usage?.find((p) => p.project === report.project)
        : summary;
    const total = managedMicros(report.total.held_usd);
    if (ledger === "request") {
        return total === managedMicros(scope?.usage.inference?.held_usd ?? "0");
    }
    const finished =
        managedMicros(report.by_status.needs_cleanup.held_usd) +
        managedMicros(report.by_status.needs_evidence.held_usd);
    if (report.profile) {
        const current = summary.compute_profile;
        return (
            current?.name === report.profile &&
            total === managedMicros(current.held_usd) &&
            finished === managedMicros(current.finished_held_usd)
        );
    }
    return (
        finished === managedMicros(scope?.finished_compute_held_usd ?? "0") &&
        total - finished ===
            managedMicros(scope?.active_compute_held_usd ?? "0")
    );
}
