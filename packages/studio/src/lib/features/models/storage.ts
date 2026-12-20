import type { TrainedModel } from "./types.ts";

export const gib = 2 ** 30;

/** Count an authorized model archive once, even if multiple pages overlap. */
export function storageReport(models: TrainedModel[]) {
    const seen = new Set<string>();
    const rows = models.flatMap((m) => {
        const s = modelArchive(m);
        if (!s || seen.has(m.id)) return [];
        seen.add(m.id);
        return [
            {
                id: m.id,
                name: m.name,
                project: s.project,
                size: s.archive_bytes,
                rate: s.usd_per_gib_month,
            },
        ];
    });

    const entries = new Map<string, typeof rows>();
    for (const row of rows) {
        if (!entries.has(row.project)) entries.set(row.project, []);
        entries.get(row.project)?.push(row);
    }
    return { rows, groups: [...entries] };
}

const volume = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
export function archiveSize(bytes: number) {
    if (bytes >= gib) return volume.format(bytes / gib) + " GiB";
    if (bytes >= 2 ** 20) return volume.format(bytes / 2 ** 20) + " MiB";
    if (bytes >= 1024) return volume.format(bytes / 1024) + " KiB";
    return bytes + " B";
}

export function modelArchive(m: TrainedModel) {
    const s = m.storage;
    if (
        m.access.allowed !== true ||
        !s ||
        !Number.isSafeInteger(s.archive_bytes) ||
        s.archive_bytes < 1 ||
        s.archive_bytes > 64 * gib ||
        typeof s.project !== "string" ||
        !/^[a-z][a-z0-9-]{0,62}$/.test(s.project)
    )
        return null;
    return s;
}

const validRate = /^(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,8})?$/;
const money = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 4,
});

export function storageRate(input: string) {
    return validRate.test(input) ? Number(input) : null;
}
export function estimate(bytes: number, rate: number) {
    const amount = (bytes / gib) * rate;
    return amount > 0 && amount < 0.0001 ? "<$0.0001" : money.format(amount);
}
