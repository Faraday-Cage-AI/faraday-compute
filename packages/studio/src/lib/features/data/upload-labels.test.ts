import { it, expect } from "vitest";
import { startLabels, projectLabels } from "./upload-labels.ts";
import { parseUpload } from "./upload.ts";

const parse = (rows: string[]) =>
    startLabels(parseUpload(rows.join("\n"), "replies.csv"));

it("does not infer ranks on unfamiliar, mapped or mixed exports", () => {
    for (const row of [
        "question,group,answer,rejected",
        "question,group,chosen,rejected",
        "prompt,group,reply_a,reply_c",
        "prompt,group,reply_a,reply_b,context",
        "prompt,group,answer_a,response_b",
        "prompt,customer_name",
        "question,group,rating",
    ])
        expect(parse([row, row])).toBeNull();
});
it("checks unranked inputs locally and projects only strict choices as preference pairs", () => {
    const labels = parse([
        "prompt,group,reply_a,reply_b",
        "One,g1,approved,other",
        "Two,g2,other,approved",
        "Three,g3,ok,okay",
        "Four,g4,wrong,also wrong",
        "Five,g5,one,two",
        "Secret,g6,contact@example.org,skip",
        "Six,g7,same,Same",
        "One,g1,approved,other",
        "Seven,g8,missing,",
    ])!;
    expect(labels.rows).toHaveLength(5);
    expect(labels.omitted).toEqual([7, 8, 9, 10]);
    expect(JSON.stringify(labels)).not.toContain("contact@example.org");
    const [a, b] = labels.rows;
    const decisions = [
        "a",
        "b",
        "tie",
        "skip",
        { written: "  My reply  " },
    ] as const;
    const pairs = projectLabels(labels.rows, [...decisions], true);
    expect(pairs.review.rows).toEqual([
        {
            row: 2,
            prompt: "One",
            group: "g1",
            answer: a.replies![0],
            rejected: a.replies![1],
        },
        {
            row: 3,
            prompt: "Two",
            group: "g2",
            answer: b.replies![1],
            rejected: b.replies![0],
        },
    ]);
    const chosen = projectLabels(labels.rows, [...decisions], false);
    expect(chosen.review.rows.map((r) => r.row)).toEqual([2, 3, 6]);
    expect(chosen.review.rows[2].answer).toBe("My reply");
    expect(JSON.stringify(chosen.parsed)).not.toMatch(
        /rejected|reply_a|reply_b|Three|Four/,
    );
});
it("rechecks written answers and preserves the group boundary on prompt-only exports", () => {
    const source = parse([
        "thread_id,user_message",
        "1,Hello",
        "1,Hello again",
        "2,What time?",
        "3,Unrelated",
        "4,private@example.org",
        ",Missing group",
    ])!;
    expect(source.paired).toBe(false);
    expect(source.omitted).toEqual([6, 7]);
    const { review } = projectLabels(
        source.rows,
        [
            { written: "Hi" },
            { written: "Hello" },
            { written: "later" },
            { written: "try@example.org" },
        ],
        false,
    );
    expect(review.groups).toBe(2);
    expect(review.rows.map((r) => r.row)).toEqual([2, 3, 4]);
    expect(review.skipped).toEqual([
        { row: 5, reason: "Possible contact or secret" },
    ]);
    expect(
        projectLabels(source.rows, [{ written: "Hi" }], true).parsed.inputs,
    ).toEqual([]);
});

it.each(["records.json", "records.jsonl"])(
    "preserves a mixed %s export in source order",
    (name) => {
        const mixed = [
            { prompt: "One", group: "g1" },
            { prompt: "Two", group: "g2", reply_a: "OK", reply_b: "Better" },
            { prompt: "Three", group: "g3" },
            { prompt: "Four", group: "g4", reply_a: "", reply_b: "missing" },
            { prompt: "private@example.org", group: "g5" },
        ];
        const labels = startLabels(
            parseUpload(
                name.endsWith(".json")
                    ? JSON.stringify(mixed)
                    : mixed.map((o) => JSON.stringify(o)).join("\n"),
                name,
            ),
        )!;
        expect(labels.omitted).toEqual([4, 5]);
        expect(labels.rows.map((row) => [row.row, !!row.replies])).toEqual([
            [1, false],
            [2, true],
            [3, false],
        ]);
        const choices = [
            { written: "First" },
            "a",
            { written: "Third" },
        ] as const;
        expect(
            projectLabels(labels.rows, [...choices], true).review.rows.map(
                (r) => r.row,
            ),
        ).toEqual([2]);
        expect(
            projectLabels(labels.rows, [...choices], false).review.rows.map(
                (r) => r.row,
            ),
        ).toEqual([1, 2, 3]);
        const partial = [
            ...mixed,
            { prompt: "More", group: "g6", reply_a: "One" },
        ];
        expect(
            startLabels(parseUpload(JSON.stringify(partial), "rows.json")),
        ).toBeNull();
    },
);
