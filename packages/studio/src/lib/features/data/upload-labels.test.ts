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

it("keeps row facts separate until chosen and pairs them by source record after exclusions", () => {
    const source = parse([
        "group,question,Context",
        "first,Status?,Ready tomorrow.",
        "bad,private@example.org,Other order.",
        "second,Status?,Pickup only.",
    ])!;
    expect(source.omitted).toEqual([3]);
    expect(source.rows.map((r) => r.prompt)).toEqual(["Status?", "Status?"]);
    expect(source.context).toEqual({
        rows: [
            { row: 2, prompt: "Status? Ready tomorrow.", group: "first" },
            { row: 4, prompt: "Status? Pickup only.", group: "second" },
        ],
    });
    expect(JSON.stringify(source)).not.toMatch(/Other order|private@/);
    expect(parse(["prompt,group,other", "Tell me,id,Only"])).toBeNull();
});

it.each([
    "",
    "N/A",
    "name@example.org",
    "secret=hidden",
    '"line\nbreak"',
    "x".repeat(4000),
])(
    "withholds all row facts if one usable request has invalid context",
    (invalid) => {
        const source = parse([
            "prompt,group,context",
            "First,a,Do not include",
            "Second,b," + invalid,
        ])!;
        expect(source.rows.map((r) => r.prompt)).toEqual(["First", "Second"]);
        expect(source.context).toEqual({ blocked: 3 });
        expect(JSON.stringify(source)).not.toMatch(
            /Do not include|hidden|example.org/,
        );
    },
);
it("checks the assembled text for private details spanning two columns", () => {
    const source = parse(["prompt,group,context", "Bearer,first,only-part"]);
    expect(source?.context).toEqual({ blocked: 2 });
});

it("keeps missing and non-text fields out of JSON requests", () => {
    for (const context of [undefined, { a: "one" }, ["two"], false, 3]) {
        const file = JSON.stringify([
            { prompt: "What is the status?", group: "first", context },
            { prompt: "Two", group: "second", context: "safe" },
        ]);
        expect(startLabels(parseUpload(file, "facts.json"))?.context).toEqual({
            blocked: 1,
        });
    }
});

it.each([
    ["orders.csv", ","],
    ["orders.csv", ";"],
    ["orders.tsv", "\t"],
])(
    "keeps grouped requests but withholds facts when the last context cell is absent in %s",
    (name, separator) => {
        const text = [
            "prompt|group|context",
            "One|first|First record",
            "Two|second",
        ]
            .join("\n")
            .replaceAll("|", separator);
        const source = startLabels(parseUpload(text, name))!;
        expect(source.context).toEqual({ blocked: 3 });
        expect(source.rows.map((r) => r.prompt)).toEqual(["One", "Two"]);
        expect(JSON.stringify(source)).not.toContain("First record");
    },
);
it("never pads an answer, group or unknown column", () => {
    for (const header of [
        "prompt\tanswer\tcontext",
        "prompt\tcontext\tgroup",
        "group\tprompt\trecord",
        "group\tprompt\tanswer\tcontext",
    ]) {
        const values = header.split("\t").slice(0, -1).join("\t");
        expect(
            parseUpload(header + "\n" + values, "upload.tsv").inputs[0].data,
        ).toBeNull();
    }
});

it.each([".json", ".jsonl"])(
    "distinguishes a numeric fact from text in %s without rounding the group",
    (ext) => {
        const read = (value: string) => {
            const record =
                '{"prompt":"How many?","group":9007199254740993,"Context":' +
                value +
                "}";
            return startLabels(
                parseUpload(
                    ext === ".json" ? "[" + record + "]" : record,
                    "draft" + ext,
                ),
            );
        };
        expect(read("3")?.context).toEqual({ blocked: 1 });
        expect(read('"3"')?.context).toEqual({
            rows: [
                { row: 1, prompt: "How many? 3", group: "9007199254740993" },
            ],
        });
    },
);
