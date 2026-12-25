import {
    validPlacement,
    type CustomerCompute,
} from "../training/customer-compute.ts";
import { budgetMoney } from "#lib/format/index.ts";
import { gib, storageRate } from "#lib/features/models/storage.ts";
import { managedMicros } from "#lib/features/training/managed.ts";

export type Project = { project: string; limit_usd: string };
export type Policy = {
    limit_usd: string;
    reset_day: number;
    storage_reserve_usd: string;
    archive_usd_per_gib_month?: string | null;
    projects: Project[];
};
type Amounts = { held_usd: string; recorded_usd: string };
type Holds = {
    active_compute_held_usd?: string;
    finished_compute_held_usd?: string;
};
export const kinds = {
    training: "Training",
    serving: "GPU serving",
    evaluation: "Saved model evaluations",
    inference: "Inference and evaluation requests",
} as const;
type Activity = Partial<Record<keyof typeof kinds, Amounts>>;
export type ProjectUsage = Amounts &
    Holds & {
        project: string;
        archive_bytes?: number;
        archive_reserve_usd?: string;
        usage: Activity;
    };
type Limit = Amounts & {
    limit_usd: string;
    available_usd: string;
    over_limit_usd: string;
    status: "ok" | "near" | "exhausted";
};
export type Summary = Amounts &
    Holds & {
        revision: number;
        period_start: string;
        next_reset: string;
        reset_day: number;
        storage_reserve_usd: string;
        archive_usd_per_gib_month?: string | null;
        suggested_archive_usd_per_gib_month?: string;
        archive_accounting_unavailable?: boolean;
        archive_reserve_usd?: string;
        archive_bytes?: number;
        archive_pending_bytes?: number;
        verified_archives?: number;
        pending_archives?: number;
        limit_usd?: string;
        available_usd?: string;
        over_limit_usd?: string;
        status?: Limit["status"];
        usage: Activity;
        project_usage?: ProjectUsage[];
        compute_profile?: {
            customer_compute?: CustomerCompute;
            profile_sha256?: string;
            execution?: string;
            name: string;
            project: string;
            limit_usd: string;
            available_usd: string;
            recorded_charges_usd: string;
            held_usd: string;
            finished_held_usd: string;
        };
        projects: (Project & Limit & { archive_reserve_usd?: string })[];
        history?: {
            revision: number;
            changed_at: string;
            actor: string;
            policy: Policy;
        }[];
    };
export const amountPattern = "[0-9]{1,10}([.][0-9]{1,6})?";
const amount = new RegExp("^" + amountPattern + "$");
const maxLimit = "1000000000";
const maxMicros = managedMicros(maxLimit);
export function checkDraft(draft: Policy) {
    if (draft.projects.length > 32) return "Choose at most 32 project limits.";
    if (
        draft.archive_usd_per_gib_month != null &&
        !storageRate(draft.archive_usd_per_gib_month)
    )
        return "Enter a positive rate below 10,000 with up to eight decimal places, or leave it blank.";
    const values = [
        draft.limit_usd,
        draft.storage_reserve_usd,
        ...draft.projects.map((p) => p.limit_usd),
    ];
    if (values.some((v) => !amount.test(v) || managedMicros(v) > maxMicros))
        return "Use USD amounts from 0 to 1 billion with up to six decimal places.";
    if (
        values
            .slice(1)
            .some((v) => managedMicros(v) > managedMicros(draft.limit_usd))
    )
        return "Each project limit and the storage reserve must fit within the workspace limit.";
    if (
        new Set(draft.projects.map((p) => p.project)).size !==
        draft.projects.length
    )
        return "Enter each project once.";
    if (draft.projects.some((p) => !/^[a-z][a-z0-9-]{0,62}$/.test(p.project)))
        return "Use a project name that starts with a lowercase letter and contains only lowercase letters, digits and hyphens.";
    if (
        !Number.isInteger(draft.reset_day) ||
        draft.reset_day < 1 ||
        draft.reset_day > 31
    )
        return "Choose a day from 1 to 31.";
    return "";
}
export type Preview = Pick<
    Summary,
    | "revision"
    | "reset_day"
    | "period_start"
    | "next_reset"
    | "held_usd"
    | "recorded_usd"
    | "archive_bytes"
    | "project_usage"
    | "archive_accounting_unavailable"
>;

// Match the ledger. Round up once across all billed bytes, down to $0.000001.
export function archiveMicros(bytes: number, rate?: string | null) {
    if (!rate || !storageRate(rate)) return 0n;
    const [whole, fraction = ""] = rate.split(".");
    const units = BigInt(whole + fraction.padEnd(8, "0"));
    const divisor = BigInt(gib) * 100n;
    return (BigInt(bytes) * units + divisor - 1n) / divisor;
}
export function remaining(
    summary: Amounts & { archive_bytes?: number },
    draft: Policy,
) {
    return managedMicros(draft.limit_usd) - committed(summary, draft);
}

function committed(
    summary: Amounts & { archive_bytes?: number },
    draft: Policy,
) {
    return (
        managedMicros(summary.recorded_usd) +
        managedMicros(summary.held_usd) +
        managedMicros(draft.storage_reserve_usd) +
        archiveMicros(
            summary.archive_bytes ?? 0,
            draft.archive_usd_per_gib_month,
        )
    );
}

/** Invert the preview using the same ledger period and micro-dollar rounding. */
export function limitForBalance(
    period: Preview,
    draft: Policy,
    target: string,
    profile?: Summary["compute_profile"],
) {
    if (!amount.test(target))
        return { error: "Enter a USD balance with up to six decimal places." };
    if (
        period.reset_day !== draft.reset_day ||
        (period.archive_accounting_unavailable &&
            draft.archive_usd_per_gib_month)
    )
        return { error: "Check the current period and archive sizes first." };
    // A first draft has no limit yet. Check all other inputs before doing math.
    const invalid = checkDraft({ ...draft, limit_usd: maxLimit });
    if (invalid) return { error: invalid };
    const cost = committed(period, draft);
    const desired = managedMicros(target);
    const total = cost + desired;
    if (total > maxMicros)
        return { error: "The monthly limit would exceed $1 billion." };
    const limit = microDecimal(total);
    const error = checkDraft({ ...draft, limit_usd: limit });
    if (error) return { error };

    // A project and its compute profile can count the same spending. Show
    // each gap separately, including any amount already above that limit.
    const projectGaps: { project: string; short: bigint }[] = [];
    for (const project of draft.projects) {
        const balance = projectBalance(
            period,
            project,
            draft.archive_usd_per_gib_month,
            desired,
        );
        if (balance && balance.available < desired)
            projectGaps.push({
                project: project.project,
                short: desired - balance.left,
            });
    }
    let computeGap = 0n;
    if (profile && managedMicros(profile.available_usd) < desired) {
        const excess =
            managedMicros(profile.recorded_charges_usd) +
            managedMicros(profile.held_usd) -
            managedMicros(profile.limit_usd);
        computeGap =
            desired -
            managedMicros(profile.available_usd) +
            (excess > 0n ? excess : 0n);
    }
    return { limit, committed: cost, computeGap, projectGaps };
}
export function microDecimal(value: bigint) {
    return decimal(
        String(value / 1000000n) +
            "." +
            String(value % 1000000n).padStart(6, "0"),
    );
}
/** The ledger compares remaining microdollars times five against the limit. */
export function warningLabel(limit: string, left: bigint) {
    const total = managedMicros(limit);
    const lastFifth = total / 5n;
    if (left <= 0n || !lastFifth) return "";
    const at = budgetMoney(Number(total - lastFifth) / 1_000_000);
    const gap = left - lastFifth;
    if (gap <= 0n) return "Already at the 80% warning (" + at + ").";
    return (
        "80% warning at " +
        at +
        " · " +
        budgetMoney(Number(gap) / 1_000_000) +
        " to go"
    );
}

export function projectBalance(
    period: Preview,
    project: Project,
    rate: string | null | undefined,
    workspaceLeft: bigint,
) {
    if (
        !period.project_usage ||
        (rate && period.archive_accounting_unavailable)
    )
        return;
    const row = period.project_usage.find((p) => p.project === project.project);
    const committed = row
        ? managedMicros(row.held_usd) +
          managedMicros(row.recorded_usd) +
          archiveMicros(row.archive_bytes ?? 0, rate)
        : 0n;
    const left = managedMicros(project.limit_usd) - committed;
    return {
        committed,
        left,
        available:
            left <= 0n || workspaceLeft <= 0n
                ? 0n
                : left < workspaceLeft
                  ? left
                  : workspaceLeft,
        shared: workspaceLeft < left,
    };
}
export function decimal(value: string) {
    return value.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
}
export function dateLabel(utc: string) {
    return new Date(utc + "T00:00:00Z").toLocaleDateString(undefined, {
        timeZone: "UTC",
        month: "short",
        day: "numeric",
        year: "numeric",
    });
}

export function matchesWorkspace(info: Summary, workspace: string) {
    const profile = info.compute_profile;
    if (!profile) return true;
    const {
        customer_compute: account,
        execution,
        profile_sha256: pin,
    } = profile;
    if (account === undefined && pin === undefined && execution === undefined)
        return true; // Standard operator or an older Studio release.
    return (
        !!account &&
        typeof account.provider === "string" &&
        typeof account.reference_suffix === "string" &&
        typeof account.workspace === "string" &&
        account.workspace === workspace &&
        validPlacement(account, execution) &&
        typeof pin === "string" &&
        /^[a-f0-9]{64}$/.test(pin)
    );
}
