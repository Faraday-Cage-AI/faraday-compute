export interface Save {
    step: number;
    bytes: number;
    saved_at: string;
    review_sha256: string;
}
export interface Storage {
    count: number;
    bytes: number;
}
export interface Rule {
    saved_before: string;
    keep_latest: number;
    keep_steps: number[];
    before_step?: number | null;
    review_sha256?: string | null;
}
export interface Preview {
    run_id: string;
    request: Rule;
    review_sha256: string;
    active: boolean;
    preview_only: boolean;
    compute_reserved: boolean;
    total: Storage;
    eligible: Storage;
    verified_latest: Save & {
        run_id: string;
        remaining_steps: number;
        verified_at: string;
        compute_reserved: boolean;
    };
    offset: number;
    items: (Save & { reason: keyof typeof reasons; files: string[] })[];
    next_before: number | null;
}

export const reasons = {
    active: "Keep · run still open",
    latest: "Keep · newest",
    selected: "Keep · selected",
    recent: "Keep · within date range",
    eligible: "Eligible",
};

export function ruleFor(
    date: string,
    latest: string,
    extra: string,
): Rule | null {
    const parts = extra.trim() ? extra.split(",").map((s) => s.trim()) : [];
    if (
        !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(date) ||
        ![latest, ...parts].every((s) => /^[1-9][0-9]{0,3}$/.test(s)) ||
        parts.length > 25 ||
        new Set(parts).size !== parts.length
    )
        return null;
    return {
        saved_before: date,
        keep_latest: Number(latest),
        keep_steps: parts.map(Number),
    };
}

const files = [
    "adapter_config.json",
    "adapter_model.safetensors",
    "optimizer.pt",
    "scheduler.pt",
    "rng_state.pth",
    "trainer_state.json",
];
const digest = /^[0-9a-f]{64}$/;

// Bind the new page to both the requested review and the already displayed save totals.
export function checkPreview(
    value: Preview,
    rule: Rule,
    offset: number,
    id: string,
    total: Storage,
    newest: Save,
    maxSteps: number,
) {
    const {
        request,
        eligible,
        verified_latest: verified,
        items,
        next_before: next,
    } = value;
    if (
        value.run_id !== id ||
        value.preview_only !== true ||
        value.compute_reserved !== false ||
        !digest.test(value.review_sha256) ||
        typeof value.active !== "boolean" ||
        request.saved_before !== rule.saved_before ||
        request.keep_latest !== rule.keep_latest ||
        JSON.stringify(request.keep_steps) !==
            JSON.stringify(rule.keep_steps) ||
        (request.before_step ?? null) !== (rule.before_step ?? null) ||
        (request.review_sha256 ?? null) !== (rule.review_sha256 ?? null) ||
        (rule.review_sha256 && value.review_sha256 !== rule.review_sha256) ||
        value.total.count !== total.count ||
        value.total.bytes !== total.bytes ||
        verified.run_id !== id ||
        verified.step !== newest.step ||
        verified.review_sha256 !== newest.review_sha256 ||
        verified.bytes !== newest.bytes ||
        verified.remaining_steps !== maxSteps - newest.step ||
        verified.compute_reserved !== false ||
        !Number.isFinite(Date.parse(verified.verified_at)) ||
        !Number.isSafeInteger(eligible.count) ||
        eligible.count < 0 ||
        eligible.count > Math.max(0, total.count - rule.keep_latest) ||
        !Number.isSafeInteger(eligible.bytes) ||
        eligible.bytes < eligible.count ||
        eligible.bytes > total.bytes - newest.bytes ||
        (eligible.count === 0 && eligible.bytes !== 0) ||
        (value.active && eligible.count) ||
        !Array.isArray(items) ||
        !items.length ||
        value.offset !== offset ||
        items.length !== Math.min(25, total.count - offset) ||
        (next === null) !== (offset + items.length === total.count) ||
        (!rule.before_step &&
            (items[0].step !== newest.step ||
                items[0].review_sha256 !== newest.review_sha256 ||
                items[0].bytes !== newest.bytes)) ||
        (next !== null && (items.length !== 25 || next !== items.at(-1)?.step))
    )
        throw new Error();
    let cursor = rule.before_step ?? maxSteps;
    let pageBytes = 0;
    let count = 0,
        bytes = 0;
    for (const [index, item] of items.entries()) {
        const names = [
            ...files,
            ...(item.files.includes("scaler.pt") ? ["scaler.pt"] : []),
            "recovery.json",
        ];
        if (
            !Number.isInteger(item.step) ||
            item.step < 1 ||
            item.step >= cursor ||
            !Number.isSafeInteger(item.bytes) ||
            item.bytes < 1 ||
            !Number.isFinite(Date.parse(item.saved_at)) ||
            !digest.test(item.review_sha256) ||
            !Object.hasOwn(reasons, item.reason) ||
            (item.reason === "active") !== value.active ||
            JSON.stringify(names) !== JSON.stringify(item.files)
        )
            throw new Error();
        cursor = item.step;
        pageBytes += item.bytes;
        if (item.reason === "eligible") {
            if (
                offset + index < rule.keep_latest ||
                rule.keep_steps.includes(item.step) ||
                Date.parse(item.saved_at) >= Date.parse(rule.saved_before)
            )
                throw new Error();
            count++;
            bytes += item.bytes;
        }
    }
    if (
        pageBytes > total.bytes ||
        count > eligible.count ||
        bytes > eligible.bytes ||
        (!rule.before_step &&
            !next &&
            (count !== eligible.count ||
                bytes !== eligible.bytes ||
                pageBytes !== total.bytes))
    )
        throw new Error();
    return value;
}
