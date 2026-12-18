import type { Trial } from "./local-lora.ts";

export function modelChoice(trial?: Trial) {
    const review = trial?.review;
    if (!review) return;
    const later = trial?.result;
    const latestId = trial?.result_id;
    const prior = later?.previous;
    if (!latestId || !later || !/^[a-f0-9]{64}$/.test(review.sha256))
        throw new Error();
    if (!review.alternative_id) {
        if (review.active_id !== latestId) throw new Error();
        return;
    }
    const newer = review.active_id === latestId;
    if (
        !prior ||
        prior.run_id === latestId ||
        (newer
            ? review.alternative_id !== prior.run_id
            : review.alternative_id !== latestId ||
              review.active_id !== prior.run_id)
    )
        throw new Error();
    const old = {
        run: prior.run_id,
        adapter: prior.adapter_sha256,
        correct: prior.tuned.correct,
        names: trial?.earlier_names,
    };
    const fresh = {
        run: latestId,
        adapter: later.adapter_sha256,
        correct: later.tuned.correct,
        names: trial?.label_names,
    };
    const losses = [];
    let fixes = 0;
    let oldCorrect = 0;
    let newCorrect = 0;
    for (const row of later.rows) {
        if (row.previous === undefined) throw new Error();
        if (row.previous === row.expected) oldCorrect++;
        if (row.tuned === row.expected) newCorrect++;
        const before = newer ? row.tuned : row.previous;
        const after = newer ? row.previous : row.tuned;
        if (before === row.expected && after !== row.expected)
            losses.push({ ...row, wrong: after });
        if (before !== row.expected && after === row.expected) fixes++;
    }
    if (
        losses.length !== (newer ? prior.fixed : prior.regressions) ||
        fixes !== (newer ? prior.regressions : prior.fixed) ||
        oldCorrect !== old.correct ||
        newCorrect !== fresh.correct
    )
        throw new Error();
    return {
        current: newer ? fresh : old,
        other: newer ? old : fresh,
        newer,
        losses,
        fixes,
    };
}
export type ModelChoice = NonNullable<ReturnType<typeof modelChoice>>;
