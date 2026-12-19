import {
    cleanUpload,
    field,
    pairCoverage,
    privateHeader,
    reservedInput,
    type Mapping,
    type ParsedUpload,
} from "./upload.ts";

/** Counts stay separate from the underlying records. Present this exact list before dispatch. */
export function profileColumns(parsed: ParsedUpload) {
    return parsed.columns.flatMap((name) => {
        if (
            name.length > 80 ||
            !/^\p{L}[\p{L}0-9 _.-]*$/u.test(name) ||
            privateHeader(name) ||
            /^(?:sk-|gh[pousr]_|AKIA|fc[ti]_|eyJ|Bearer )/i.test(name)
        )
            return [];
        const values = parsed.inputs.flatMap(({ data }) => {
            if (!data || !Object.hasOwn(data, name)) return [];
            const value = field(data[name]);
            return /^(?:null|n\/a|undefined|nan)?$/i.test(value) ? [] : [value];
        });
        return values.length
            ? [{ name, present: values.length, distinct: new Set(values).size }]
            : [];
    });
}

export type ColumnPlan = {
    request_id: string;
    model_requests: number;
    mapping: Mapping;
    extras: string[];
};

/** Never trust model output as an edit. Check the proposed projection against the actual rows. */
export function checkPlan(
    parsed: ParsedUpload,
    plan: ColumnPlan,
    pairs: boolean,
    excluded: ReadonlySet<number>,
    mask: boolean,
) {
    const mapping = { ...plan.mapping };
    const extras = plan.extras;
    const names = new Set(profileColumns(parsed).map((column) => column.name));
    if (
        !Array.isArray(extras) ||
        extras.length > 16 ||
        Object.keys(mapping).some(
            (k) => !["group", "prompt", "answer", "rejected"].includes(k),
        ) ||
        !mapping.group ||
        !mapping.prompt ||
        !mapping.answer ||
        [mapping.prompt, ...extras].some(
            (k) => typeof k !== "string" || reservedInput(k),
        ) ||
        [...Object.values(mapping), ...extras].some((k) => !names.has(k))
    )
        throw new Error("Check the source columns and choose fields manually.");
    if (
        mapping.rejected &&
        (!pairs ||
            pairCoverage(parsed, mapping, excluded, { extras, mask })
                ?.preferAnswers)
    )
        delete mapping.rejected;
    const review = cleanUpload(parsed, mapping, excluded, { extras, mask });
    if (!review || review.groups < 3 || review.copies.length)
        throw new Error(
            "The suggestion did not pass the row checks. Choose the columns manually.",
        );
    return {
        mapping,
        extras,
        kept: review.rows.length,
        skipped: review.skipped.length,
    };
}
