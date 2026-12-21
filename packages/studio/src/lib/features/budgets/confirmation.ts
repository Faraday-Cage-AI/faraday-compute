import { checkDraft, decimal, type Policy, type Summary } from "./budget.ts";

export type Difference = {
    name: string;
    saved: string;
    draft: string;
    apply: (edit: Policy) => void;
};

export function editableBudget(summary: Summary): Policy {
    return {
        limit_usd:
            summary.limit_usd === undefined ? "" : decimal(summary.limit_usd),
        reset_day: summary.reset_day,
        storage_reserve_usd: decimal(summary.storage_reserve_usd),
        archive_usd_per_gib_month: summary.archive_usd_per_gib_month,
        projects: summary.projects.map(({ project, limit_usd }) => ({
            project,
            limit_usd: decimal(limit_usd),
        })),
    };
}

// Prices can use eight decimal places. Preserve all significant digits, even
// when two rates would display as the same number of cents.
function usd(value: string) {
    const [whole, part = ""] = decimal(value).split(".");
    return "$" + whole.replace(/^0+(?=\d)/, "") + "." + part.padEnd(2, "0");
}

export function compareBudget(
    originalRevision: number,
    draft: Policy,
    saved: Summary,
): Difference[] {
    // Postgres identity values can skip after rollback. The server still
    // enforces expected_revision under the workspace write lock.
    if (
        !Number.isSafeInteger(saved.revision) ||
        saved.revision <= originalRevision ||
        typeof saved.limit_usd !== "string" ||
        typeof saved.available_usd !== "string" ||
        typeof saved.storage_reserve_usd !== "string" ||
        !Array.isArray(saved.projects) ||
        checkDraft({ ...saved, limit_usd: saved.limit_usd })
    )
        throw new Error("Invalid budget confirmation");

    const changes: Difference[] = [];
    function compare(
        name: string,
        current: string,
        requested: string,
        apply: Difference["apply"],
    ) {
        if (current !== requested)
            changes.push({ name, saved: current, draft: requested, apply });
    }
    compare(
        "Monthly limit",
        usd(saved.limit_usd),
        usd(draft.limit_usd),
        (edit) => {
            edit.limit_usd = draft.limit_usd;
        },
    );
    compare(
        "Reset day (UTC)",
        String(saved.reset_day),
        String(draft.reset_day),
        (edit) => {
            edit.reset_day = draft.reset_day;
        },
    );
    compare(
        "Storage reserve",
        usd(saved.storage_reserve_usd),
        usd(draft.storage_reserve_usd),
        (edit) => {
            edit.storage_reserve_usd = draft.storage_reserve_usd;
        },
    );
    const rate = (p: Policy | Summary) =>
        p.archive_usd_per_gib_month == null
            ? "Off"
            : usd(p.archive_usd_per_gib_month);
    compare("Archive rate per GiB-month", rate(saved), rate(draft), (edit) => {
        edit.archive_usd_per_gib_month = draft.archive_usd_per_gib_month;
    });
    const limits = (p: Summary | Policy) =>
        new Map(p.projects.map((row) => [row.project, row.limit_usd]));
    const current = limits(saved);
    const requested = limits(draft);
    const price = (value?: string) =>
        value === undefined ? "No cap" : usd(value);
    for (const project of new Set([...current.keys(), ...requested.keys()])) {
        const value = requested.get(project);
        compare(
            "Project · " + project,
            price(current.get(project)),
            price(value),
            (edit) => {
                const row = edit.projects.find((p) => p.project === project);
                if (value === undefined)
                    edit.projects = edit.projects.filter(
                        (p) => p.project !== project,
                    );
                else if (row) row.limit_usd = value;
                else edit.projects.push({ project, limit_usd: value });
            },
        );
    }
    return changes;
}
